"""CI must open the website in a browser, and only its result may mark a commit ready to show."""

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
pytestmark = pytest.mark.skipif(not WORKFLOW.is_file(), reason="workflows excluded from source distribution")
SHA = "a" * 40

# Only shell builtins and these two stand-ins are available to the step.
FAKE_GH = r"""
sleep() { :; }
gh() {
  printf '%s\n' "$*" >>requests
  local left
  read -r left <refusals
  echo "$((left - 1))" >refusals
  [[ "$left" -le 0 ]]
}
"""


def jobs():
    return yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)["jobs"]


def test_every_other_job_has_a_say_in_the_marker_and_none_can_fail_quietly():
    every = jobs()
    marker = every.pop("demo-verified")
    assert sorted(marker["needs"]) == sorted(every)
    # A job that hangs would leave the commit without an answer for hours.
    assert all("timeout-minutes" in job for job in (marker, *every.values()))
    # One that hides a failure would count as passed. One that skips itself leaves every commit unverified.
    assert "|| true" not in WORKFLOW.read_text()
    assert not any({"if", "continue-on-error"} & set(job) for job in every.values())
    for step in (step for job in every.values() for step in job["steps"]):
        # Keeping a log of what went wrong is fine. A check that can be skipped is not.
        assert "continue-on-error" not in step and "failure()" in step.get("if", "failure()")


def test_marker_runs_on_dev_alone_and_can_only_write_a_commit_status():
    marker = jobs()["demo-verified"]
    # A pull request runs on refs/pull. A cancelled run says nothing about its commit.
    assert marker["if"] == "${{ !cancelled() && github.ref == 'refs/heads/dev' }}"
    assert marker["permissions"] == {"statuses": "write"}
    triggers = yaml.load(WORKFLOW.read_text(), Loader=yaml.BaseLoader)["on"]
    # On pull_request_target the ref is dev itself, for a commit that is not on it yet.
    assert set(triggers) == {"push", "pull_request", "workflow_dispatch"}
    push = triggers["push"]
    assert "dev" in push["branches"] and set(push) == {"branches"}  # a path filter would skip commits
    (step,) = marker["steps"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "uses" not in step and step["env"]["RESULTS"] == "${{ join(needs.*.result, ' ') }}"


@pytest.mark.skipif(os.name != "posix" or not shutil.which("bash"), reason="Linux runner step")
@pytest.mark.parametrize(
    ("results", "refusals", "state", "requests"),
    [
        ("success success success success", 0, "success", 1),
        ("success", 2, "success", 3),
        ("success success success", 3, None, 3),
        ("success failure success success", 0, "failure", 1),
        ("cancelled success success success", 0, "failure", 1),
        ("success success success skipped", 0, "failure", 1),
        ("", 0, "failure", 1),
        ("unsuccessful", 0, "failure", 1),
    ],
)
def test_only_a_full_set_of_passing_jobs_marks_the_commit(tmp_path, results, refusals, state, requests):
    step = jobs()["demo-verified"]["steps"][0]["run"]
    (tmp_path / "requests").touch()
    (tmp_path / "refusals").write_text(f"{refusals}\n")
    result = subprocess.run(
        [shutil.which("bash"), "--noprofile", "--norc", "-e", "-c", FAKE_GH + step],  # as a runner does
        env={
            "PATH": str(tmp_path),
            "GITHUB_REPOSITORY": "example/advisor",
            "GITHUB_SHA": SHA,
            "RESULTS": results,
            "RUN_URL": "https://example.invalid/run",
        },
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=5,
    )
    sent = (tmp_path / "requests").read_text().splitlines()
    assert (result.returncode == 0) == bool(state), result.stdout + result.stderr
    assert len(sent) == requests and len(set(sent)) == 1
    assert sent[0].startswith(f"api --method POST repos/example/advisor/statuses/{SHA} --silent -f state=")
    assert f"-f state={state or 'success'} -f context=demo/verified -f description=" in sent[0]
    assert ("Ready to show" in result.stdout) == (state == "success")
    text = sent[0].partition("description=")[2].partition(" -f target_url=")[0]
    assert 0 < len(text) <= 140  # GitHub refuses a longer one


def test_website_job_runs_the_browser_suite_on_a_local_worker():
    job = jobs()["website-browser"]
    assert job["steps"][-1]["run"] == "npm run test:local"
    script = yaml.safe_load((ROOT / "website/package.json").read_text())["scripts"]
    assert script["test:local"] == "npm run build && node tests/local.mjs npm run test:browser"
    assert script["test:browser"] == "node tests/browser.mjs"
    # The suite builds its fictional snapshots with uv. Set up exactly what the Advisor browser job does.
    setup, proven = ([step | {"name": ""} for step in j["steps"][:-1]] for j in (job, jobs()["browser"]))
    assert setup == proven
    source = (ROOT / "website/tests/local.mjs").read_text()
    assert re.search(r'host: "127\.0\.0\.1", port: 0, cf: false', source)
    assert "SITE_URL: url.origin" in source and "EXCLUDE 127.0.0.1" in source
