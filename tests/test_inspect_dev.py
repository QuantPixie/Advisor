"""Run the review in a throwaway Git repository with no remote, secrets, external tools or models."""

import argparse
import json
import subprocess
from datetime import UTC, datetime

import inspect_dev
import pytest
from support import dev_checks, dev_proposals, dev_report

SINCE = datetime(2026, 3, 8, 5, tzinfo=UTC)
UNTIL = datetime(2026, 3, 9, 4, tzinfo=UTC)


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    # An old commit still belongs to the push. Do not use wall time to decide which commits count.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_DATE", SINCE.isoformat())
    monkeypatch.setenv("GIT_COMMITTER_DATE", SINCE.isoformat())
    root = tmp_path / "checkout"
    root.mkdir()

    def git(*args):
        return (
            subprocess.check_output(
                ["git", "-c", "user.name=Demo", "-c", "user.email=test@example.invalid", *args], cwd=root
            )
            .decode()
            .strip()
        )

    git("init", "-q", "-b", "dev")
    (root / "old").write_text("first\n")
    (root / ".github/workflows").mkdir(parents=True)
    (root / ".github/workflows/ci.yml").write_text("run: npm test\n")
    git("add", ".")
    git("commit", "-qm", "First")
    base = git("rev-parse", "HEAD")
    git("mv", "old", "new\tname")
    git("commit", "-qm", "Change <script>alert(1)</script>")
    (root / "example").write_bytes(b"\0binary")
    (root / "advisor").mkdir()
    (root / "advisor/prompts.py").write_text("# fixture\n")
    git("add", ".")
    git("commit", "-qm", "Second")
    git("update-ref", dev_checks.DEV, "HEAD")
    head = git("rev-parse", "HEAD")
    (root / ".env").write_text("private")
    (root / "advisor/prompts.py").write_text("private")
    return root, base, head


def activity(base, head):
    def run(number, name, conclusion, sha):
        return dict(id=number, workflow=name, event="push", branch="dev", sha=sha, conclusion=conclusion)

    latest = {key: run(i, key, "success", head) for i, key in enumerate(("ci.yml", "demo.yml"), 3)}
    return {
        "branches": {"dev": head, "main": base, "demo": head},
        "base": base,
        "issues": [],
        "prs": [],
        "runs": [*latest.values(), run(2, "demo.yml", "success", base), run(1, "ci.yml", "failure", base)],
        "latest": latest,
        "recovered": {"1": 3},
        "verified": {"state": None, "fallback": None},
        "releases": [],
        "incomplete": [],
    }


def test_day_starts_at_new_york_midnight_and_clock_time_requires_an_offset():
    assert inspect_dev.since_time("2026-03-08") == SINCE
    assert inspect_dev.since_time("2026-03-09") == UNTIL
    assert inspect_dev.since_time("2026-03-09T00:00:00-04:00") == UNTIL
    with pytest.raises(argparse.ArgumentTypeError):
        inspect_dev.since_time("2026-03-09T00:00:00")


def test_review_pins_tree_groups_renames_and_separates_recovered_ci_from_current_checks(
    checkout, monkeypatch, tmp_path
):
    root, base, head = checkout
    github = activity(base, head)
    monkeypatch.setattr(inspect_dev.repo_activity, "collect", lambda *_: github)

    def verify(_, tree, output, before, after):
        assert (before, after) == (base, head)
        assert not (tree / ".git").exists() and not (tree / ".env").exists()
        assert (tree / "advisor/prompts.py").read_text() == "# fixture\n"
        yield dev_checks.check("pytest", "pass", "OK")

    monkeypatch.setattr(dev_checks, "checks", verify)
    result = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL)
    delta = result["changes"]
    assert result["status"] == "pass"
    assert len(delta["commits"]) == 2 and delta["files"] == 3 and delta["binary"] == 1
    assert (delta["added"], delta["deleted"]) == (1, 0)
    assert delta["groups"] == {"其他": 2, "Advisor": 1}
    assert [p["id"] for p in result["proposals"]] == ["demo-readiness", "prompt-regression"]
    assert result["proposals"][0]["runs"] == [1, 2]
    assert "private" not in json.dumps(result)
    assert (root / "advisor/prompts.py").read_text() == "private"
    dev_report.write(result, tmp_path)
    html = (tmp_path / "report.html").read_text()
    assert "<script>" not in html and "&lt;script&gt;" in html and "后续通过" in html
    assert "actions/runs/1" in html and "actions/runs/3" in html


def test_missing_ci_does_not_pass_and_stale_dev_never_runs_the_wrong_tree(checkout, monkeypatch, tmp_path):
    root, base, head = checkout
    github = activity(base, head)
    github["branches"]["dev"] = "b" * 40
    github["latest"]["ci.yml"] = None
    monkeypatch.setattr(inspect_dev.repo_activity, "collect", lambda *_: github)
    monkeypatch.setattr(dev_checks, "snapshot", lambda *_: pytest.fail("stale snapshot"))
    result = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL)
    assert result["status"] == "fail"  # demo and dev differ
    assert result["checks"][0]["status"] == "unknown" and result["changes"] is None
    assert [p["id"] for p in result["proposals"]][:2] == ["demo", "coverage"]
    github["branches"]["demo"] = "b" * 40
    result = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL)
    assert result["status"] == "partial"


def test_offline_is_explicitly_partial_and_rejects_injected_git_arguments(checkout, monkeypatch, tmp_path):
    root, base, head = checkout
    monkeypatch.setattr(inspect_dev.repo_activity, "collect", lambda *_: pytest.fail("unexpected gh"))
    monkeypatch.setattr(dev_checks, "checks", lambda *_: [])
    result = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL, base=base, offline=True)
    assert result["status"] == "partial" and len(result["changes"]["commits"]) == 2
    with pytest.raises(ValueError):
        dev_checks.changes(root, "--help", head)
    dev_report.write(result, tmp_path)
    assert "待核实" in (tmp_path / "report.html").read_text()


def test_only_related_changes_propose_browser_coverage_and_allow_existing_gate(tmp_path):
    ci = tmp_path / ".github/workflows/ci.yml"
    ci.parent.mkdir(parents=True)
    ci.write_text("run: npm test # npm run test:browser\n")
    website = tmp_path / "website"
    website.mkdir()
    package = website / "package.json"
    package.write_text('{"scripts":{"test":"node --test","test:browser":"node tests/browser.mjs"}}')
    assert not dev_proposals.website_gap(tmp_path, {"docs/example.md"})
    assert dev_proposals.website_gap(tmp_path, {"website/scripts/demo.mjs"})
    ci.write_text("run: npm run test:browser\n")
    assert not dev_proposals.website_gap(tmp_path, {"advisor/web/js/app.js"})


def test_failure_beats_missing_sources_and_bug_reports_require_human_review(checkout, monkeypatch, tmp_path):
    root, base, head = checkout
    github = activity(base, head)
    github["latest"]["ci.yml"]["conclusion"] = "failure"
    github["issues"] = [
        {"state": state, "number": i, "bug": True} for i, state in enumerate(("closed", "open"), 1)
    ]
    github["incomplete"] = ["prs"]
    monkeypatch.setattr(inspect_dev.repo_activity, "collect", lambda *_: github)
    monkeypatch.setattr(dev_checks, "checks", lambda *_: [dev_checks.check("pytest", "fail", "failed")])
    result = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL)
    assert result["status"] == "fail"
    assert [p["id"] for p in result["proposals"]] == [
        "ci",
        "pytest",
        "coverage",
        "demo-readiness",
        "issue-2",
        "prompt-regression",
    ]
    assert [p["priority"] for p in result["proposals"]] == ["P0", "P0", "P1", "P1", "P1", "P2"]


def test_check_hides_environment_and_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setenv("GH_TOKEN", "private")

    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)

    def fail(args, cwd, env, timeout):
        assert "GH_TOKEN" not in env
        assert env["PYTHON_DOTENV_DISABLED"] == "1"
        assert env["UV_OFFLINE"] == "1"
        assert env["PLAYWRIGHT_BROWSERS_PATH"].endswith("/.cache/ms-playwright")
        assert cwd == tmp_path and args[:4] == ["uv", "run", "--offline", "--no-sync"]
        return 1, "private"

    monkeypatch.setattr(dev_checks.isolated_tools, "run", fail)
    checked = dev_checks.run_check(tmp_path, "pytest", ["pytest"], 10)
    assert checked["status"] == "fail" and "private" not in json.dumps(checked)


def test_offline_can_replay_the_same_two_commits_after_dev_advances(checkout, tmp_path, monkeypatch):
    root, base, head = checkout
    earlier = dev_checks.git(root, "rev-parse", head + "^").decode().strip()
    monkeypatch.setattr(dev_checks, "checks", lambda *_: [])
    report = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL, base=base, offline=True, pinned=earlier)
    assert report["head"] == earlier
    assert len(report["changes"]["commits"]) == 1
    assert not report["prompts_changed"]


@pytest.mark.parametrize("manifest", ["{}", "[]", "invalid", '{"scripts":{"test":null}}'])
def test_broken_site_configuration_cannot_hide_other_checks(tmp_path, manifest):
    (tmp_path / "website").mkdir()
    (tmp_path / "website/package.json").write_text(manifest)
    assert dev_proposals.website_gap(tmp_path, {"website/package.json"}) is None


@pytest.mark.parametrize(("code", "log"), [(5, "no tests"), (0, "no summary"), (1, "browserType.launch:")])
def test_failed_setup_or_empty_results_are_not_software_regressions(monkeypatch, tmp_path, code, log):
    monkeypatch.setattr(dev_checks.isolated_tools, "run", lambda *_: (code, log))
    assert dev_checks.run_check(tmp_path, "pytest", ["pytest"], 5)["status"] == "unknown"


def test_changes_during_the_run_do_not_mix_two_versions(checkout, tmp_path, monkeypatch):
    root, base, head = checkout
    snapshots = iter([activity(base, head), activity(head, "d" * 40)])
    monkeypatch.setattr(inspect_dev.repo_activity, "collect", lambda *_: next(snapshots))
    monkeypatch.setattr(dev_checks, "checks", lambda *_: [])
    result = inspect_dev.inspect(root, tmp_path, SINCE, UNTIL)
    assert result["github"]["branches"]["dev"] == result["head"] == head
    assert result["status"] == "partial" and result["checks"][-1]["key"] == "recheck"


def test_lock_difference_does_not_run_against_other_dependencies(tmp_path):
    tree = tmp_path / "tree"
    tree.mkdir()
    (tree / "uv.lock").write_text("old")
    (tmp_path / "uv.lock").write_text("other")
    assert [row["status"] for row in dev_checks.checks(tmp_path, tree, tmp_path, None, "")] == ["unknown"]


def test_unresolved_workflows_and_screenshot_changes_have_review_criteria_without_failing_dev():
    github = activity("a" * 40, "b" * 40)
    github["runs"].append(dict(github["runs"][-1], branch="main", id=10))
    report = {
        "github": github,
        "website_gap": False,
        "prompts_changed": False,
        "demo_marked": False,
        "checks": [{"key": "visual", "status": "pass", "changed": ["390-zh-light-home.png"]}],
    }
    items = dev_proposals.proposals(report)
    assert [(item["id"], item["priority"]) for item in items] == [
        ("previous-failures", "P1"),
        ("demo-readiness", "P1"),
        ("visual-review", "P2"),
    ]
    assert items[0]["runs"] == [10]
    assert items[-1]["evidence"] == "390-zh-light" and items[-1]["acceptance"]


def test_passing_pytest_groups_warnings_as_one_proposal_without_private_paths_or_messages(
    tmp_path, monkeypatch
):
    (tmp_path / "advisor").mkdir()
    (tmp_path / "advisor/store.py").touch()
    log = (
        "tests/test_example.py: 3 warnings\n"
        f"  {tmp_path}/advisor/store.py:1200: DeprecationWarning: private\n"
        "  advisor/store.py:1200: DeprecationWarning: private again\n"
        "  /home/private/advisor/store.py:3: UserWarning: secret\n"
        "2 passed, 3 warnings in 0.30s\n"
    )
    monkeypatch.setattr(dev_checks.isolated_tools, "run", lambda *args: (0, log))
    row = dev_checks.run_check(tmp_path, "pytest", ["pytest"], 10)
    assert row["status"] == "pass" and row["warnings"] == 3
    assert row["warning_sites"] == ["advisor/store.py:1200"] and row["python"]
    report = {
        "github": activity("a" * 40, "b" * 40),
        "checks": [row],
        "demo_marked": None,
        "prompts_changed": False,
        "website_gap": False,
    }
    (item,) = [p for p in dev_proposals.proposals(report) if p["id"] == "python-warnings"]
    assert item["priority"] == "P2" and "advisor/store.py:1200" in item["evidence"]
    assert "private" not in str([row, item]) and "secret" not in str([row, item])


def test_pytest_warnings_require_a_count_in_the_result_and_cap_locations(tmp_path):
    assert dev_checks.pytest_warnings(tmp_path, "10 passed in 0.54s") == {}
    assert dev_checks.pytest_warnings(tmp_path, "1 passed, 1 warning in 0.34s")["warnings"] == 1
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/file.py").touch()
    log = "".join(f"  tests/file.py:{i}: UserWarning: ignored\n" for i in reversed(range(1, 7)))
    summary = dev_checks.pytest_warnings(tmp_path, log + "2 passed, 6 warnings in 65.32s (0:01:05)")
    assert summary["warning_sites"] == [f"tests/file.py:{i}" for i in range(1, 6)]


def marked(tmp_path, workflow="-f context=demo/verified"):
    folder = tmp_path / ".github/workflows"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "ci.yml").write_text(workflow + "\n")
    return dev_proposals.marks_demo(tmp_path)


def test_a_version_that_marks_its_own_commits_needs_no_readiness_proposal(tmp_path):
    assert dev_proposals.marks_demo(tmp_path) is None
    assert marked(tmp_path) and marked(tmp_path, "# -f context=demo/verified") is False
    # The first failed CI run went out to demo within seconds. That is what the proposal is about.
    report = {
        "github": activity("a" * 40, "b" * 40),
        "checks": [],
        "website_gap": False,
        "prompts_changed": False,
        "demo_marked": False,
    }
    assert [item["id"] for item in dev_proposals.proposals(report)] == ["demo-readiness"]
    # A version that could not be read is missing evidence, never a finding about its workflow.
    for known in (True, None):
        assert dev_proposals.proposals(report | {"demo_marked": known}) == []


@pytest.mark.parametrize(
    ("state", "ci", "status", "words"),
    [
        ("success", "success", "pass", "可以演示"),
        ("success", None, "pass", "可以演示"),
        ("success", "failure", "fail", "不一致"),
        ("success", "cancelled", "unknown", "不一致"),
        ("success", "in_progress", "unknown", "还没跑完"),
        ("failure", "failure", "fail", "先不要演示"),
        (None, "in_progress", "unknown", "还没跑完"),
        (None, "cancelled", "unknown", "按未验收处理"),
        (None, "success", "unknown", "按未验收处理"),
        (None, None, "unknown", "按未验收处理"),
    ],
)
def test_a_synced_demo_is_ready_only_with_the_marker(tmp_path, state, ci, status, words):
    base, head, earlier = "a" * 40, "b" * 40, "c" * 40
    github = activity(base, head)
    github["latest"]["ci.yml"] = ci and dict(github["latest"]["ci.yml"], conclusion=ci)
    github["verified"] = {"state": state, "fallback": None if status == "pass" else earlier}
    rows = {row["key"]: row for row in dev_proposals.tip_checks(github, marked=True)}
    assert rows["demo"]["status"] == "pass"  # in step with dev in every case
    assert rows["ready"]["status"] == status and words in rows["ready"]["detail"]
    assert "ready" not in {row["key"] for row in dev_proposals.tip_checks(github)}
    report = {
        "github": github,
        "checks": list(rows.values()),
        "changes": None,
        "head": head,
        "since": SINCE.isoformat(),
        "until": UNTIL.isoformat(),
        "status": status,
        "explicit_base": False,
        "demo_marked": True,
        "website_gap": False,
        "prompts_changed": False,
    }
    report["proposals"] = dev_proposals.proposals(report)
    urgent = [item["id"] for item in report["proposals"] if item["priority"] == "P0"]
    assert urgent == (["ci"] if ci == "failure" else [])  # said once, although two rows fail
    dev_report.write(report, tmp_path)
    html = (tmp_path / "report.html").read_text()
    assert "已同步到 dev" in html and words in html
    assert (f"commit/{earlier}" in html) == (status != "pass")


def test_browser_coverage_is_found_through_the_npm_scripts_ci_runs(tmp_path):
    changed = {"website/scripts/demo.mjs"}
    marked(tmp_path, "run: npm ci && npm test")
    (tmp_path / "website").mkdir()
    package = tmp_path / "website/package.json"
    scripts = {
        "test": "npm run build && node --test",
        "test:browser": "node tests/browser.mjs",
        "test:local": "npm run build && node tests/local.mjs npm run test:browser",
    }
    package.write_text(json.dumps({"scripts": scripts}))
    assert dev_proposals.website_gap(tmp_path, changed)
    marked(tmp_path, "run: npm run test:local")
    assert not dev_proposals.website_gap(tmp_path, changed)
    # A script by the same name that no longer opens the browser is a gap again.
    package.write_text(json.dumps({"scripts": scripts | {"test:local": "npm run build"}}))
    assert dev_proposals.website_gap(tmp_path, changed)
