"""No GitHub session, checkout or network is needed to exercise the read-only collector."""

import json
import shutil
import subprocess
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from support import repo_activity

EARLY, START, DURING, END = (f"2026-04-{day:02d}T04:00:00Z" for day in range(1, 5))
SINCE, UNTIL = map(datetime.fromisoformat, (START, END))
BASE, MID, HEAD = (char * 40 for char in "abc")


def push(before, after, at=START, kind="push"):
    return dict(ref="refs/heads/dev", before=before, after=after, timestamp=at, activity_type=kind)


def run(number, result="success", *, at=DURING, branch="dev", event="push", sha=HEAD, workflow="ci.yml"):
    return dict(
        id=number,
        path=f".github/workflows/{workflow}",
        created_at=at,
        head_branch=branch,
        event=event,
        head_sha=sha,
        status="in_progress" if result is None else "completed",
        conclusion=result,
        actor="private",
        display_title="private",
    )


@pytest.fixture
def pages(monkeypatch):
    data = {
        "branches": [dict(name=name, sha=HEAD) for name in ("main", "dev", "demo", "private")],
        "activity": [],
        "issues": [],
        "runs": [],
        "latest": [],
        "releases": [],
        "markers": {},
    }

    def gh(command, **options):
        assert command[:6] == ["gh", "api", "--hostname", "github.com", "--method", "GET"]
        assert options["timeout"] > 0 and options["stderr"] == subprocess.DEVNULL
        assert not options.get("shell") and options["check"]
        route = urlsplit(command[6])
        path = route.path.removeprefix("repos/QuantPixie/Advisor/")
        if path.startswith("commits/"):
            assert command[7:] == ["--jq", repo_activity.FIELDS["statuses"]]
            found = data["markers"].get(path.removeprefix("commits/").removesuffix("/statuses"), "")
            if isinstance(found, Exception):
                raise found
            rows = [{"state": s.removeprefix("hand:"), "own": s[:5] != "hand:"} for s in found.split()]
            return subprocess.CompletedProcess(command, 0, stdout=json.dumps(rows).encode())
        assert command[7:] == ["--jq", repo_activity.FIELDS[path]]
        query = parse_qs(route.query)
        if path == "activity":
            assert query["ref"] == ["refs/heads/dev"]
        if path == "actions/runs":
            if "created" in query:
                assert query["created"] == [f"{START}..{END}"]
                path = "runs"
            else:
                assert (
                    query["head_sha"] == [HEAD] and query["branch"] == ["dev"] and query["event"] == ["push"]
                )
                path = "latest"
        index = int(query.get("page", ["1"])[0])
        key = path if index == 1 else (path, index)
        assert key in data, f"Unexpected page {key}"
        page = data[key]
        if isinstance(page, Exception):
            raise page
        if path in {"runs", "latest"} and isinstance(page, list):
            page = {"total_count": len(page), "workflow_runs": page}
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps(page).encode())

    monkeypatch.setattr(repo_activity.subprocess, "run", gh)
    return data


def test_interval_follows_ref_moves_and_separates_issue_updates_pr_merges_and_published_releases(pages):
    pages["activity"] = [push(MID, HEAD, DURING, "pr_merge"), push(BASE, MID), push(HEAD, BASE, EARLY)]
    ticket = dict(state="open", pr=False, bug=True, created_at=EARLY, updated_at=START, body="private")
    pages["issues"] = [
        dict(ticket, number=1),
        dict(ticket, number=2, pr=True, merged=True, state="closed", created_at=START),
        dict(ticket, number=3, updated_at=END),
    ]
    release = dict(tag_name="desktop-v1.2.0", draft=False, published_at=START, prerelease=True, assets=8)
    pages["releases"] = [
        release,
        dict(release, published_at=END),
        dict(release, draft=True, published_at=None),
    ]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["incomplete"] == [] and report["base"] == BASE
    assert report["issues"] == [{"number": 1, "new": False, "state": "open", "bug": True}]
    assert report["prs"] == [{"number": 2, "new": True, "state": "merged"}]
    assert report["releases"] == [{"tag": "desktop-v1.2.0", "prerelease": True, "assets": 8}]
    assert "private" not in json.dumps(report)


def test_a_quiet_day_still_checks_the_current_dev_push_even_if_main_and_a_tag_share_its_commit(pages):
    pages["latest"] = [
        run(1, "failure", at=EARLY),
        run(2, at=EARLY, workflow="demo.yml"),
        run(3, branch="main"),
        run(4, branch="desktop-v1.2.0"),
        run(5, event="workflow_dispatch"),
        run(6, sha=BASE),
    ]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["runs"] == [] and report["base"] == HEAD and not report["incomplete"]
    assert report["latest"]["ci.yml"]["id"] == 1 and report["latest"]["ci.yml"]["conclusion"] == "failure"
    assert report["latest"]["demo.yml"]["id"] == 2
    assert "private" not in json.dumps(report)


def test_recovery_needs_a_later_success_on_the_same_workflow_event_and_branch_or_pr(pages):
    pages["runs"] = [
        run(1, "failure", at=EARLY),
        dict(run(2, "failure", at=START, sha=MID), pr=42),
        run(3, branch="main"),
        run(4, event="workflow_dispatch"),
        run(5, workflow="demo.yml"),
        run(6, "cancelled"),
        run(7),
        run(8),
        run(9, "timed_out"),
        run(10, at=END),
        run(11, None),
        dict(run(12, "failure", event="pull_request"), pr=1),
        dict(run(13, event="pull_request"), pr=2),
        dict(run(14, "failure", event="pull_request"), pr=3),
        dict(run(15, event="pull_request"), pr=3),
    ]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["recovered"] == {"2": 7, "14": 15}
    assert report["latest"] == {"ci.yml": None, "demo.yml": None}
    assert {row["id"] for row in report["runs"]} == set(range(2, 16)) - {10}
    assert any(row["conclusion"] == "in_progress" for row in report["runs"])


def test_truncated_history_and_timeouts_leave_other_sources_readable(pages, monkeypatch):
    monkeypatch.setattr(repo_activity, "LIMIT", 2)
    pages["activity"] = [push(MID, HEAD), push(BASE, MID)]
    pages["runs"] = {"total_count": 3, "workflow_runs": [run(4), run(2, "failure")]}
    pages["runs", 2] = OSError("private")
    pages["issues"] = subprocess.TimeoutExpired("private", 5)
    pages["latest"] = [run(4)]
    pages["releases"] = OSError("private")
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["base"] is None and set(report["incomplete"]) == {
        "base",
        "issues",
        "prs",
        "releases",
        "runs",
    }
    assert len(report["runs"]) == 2 and report["latest"]["ci.yml"]["id"] == 4
    assert "private" not in json.dumps(report)


def test_missing_head_never_checks_an_unrelated_run_and_rejects_invalid_metadata(pages):
    pages["branches"] = []
    pages["runs"] = [run(1), run(2, branch="dev\nprivate"), run(3, sha="private")]
    report = repo_activity.collect(SINCE, UNTIL)
    assert set(report["incomplete"]) == {"branches", "base", "runs", "latest"}
    assert [row["id"] for row in report["runs"]] == [1]
    assert "private" not in json.dumps(report)


def test_a_gap_in_dev_and_a_malformed_check_do_not_hide_the_other_checks(pages):
    pages["activity"] = [push(MID, HEAD), push(BASE, HEAD)]
    pages["latest"] = [run(5), {"error": "private"}, run(6, None), run(7, workflow="demo.yml")]
    pages["issues"] = {}
    report = repo_activity.collect(SINCE, UNTIL)
    assert set(report["incomplete"]) == {"base", "latest", "issues", "prs"}
    assert report["base"] is None
    assert report["latest"]["ci.yml"]["conclusion"] == "in_progress"
    assert report["latest"]["demo.yml"]["id"] == 7
    assert "private" not in json.dumps(report)


def test_no_implicit_local_time_or_empty_intervals(pages):
    with pytest.raises(ValueError):
        repo_activity.collect(SINCE.replace(tzinfo=None), UNTIL)
    with pytest.raises(ValueError):
        repo_activity.collect(UNTIL, UNTIL)


@pytest.mark.parametrize("source", ["latest", "runs"])
def test_a_dev_push_in_either_feed_contradicts_an_empty_activity_window(pages, source):
    pages[source] = [run(1, at=START)]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["base"] is None and report["incomplete"] == ["base"]


def test_paginated_run_recovery_and_issue_or_pr_updates(pages, monkeypatch):
    monkeypatch.setattr(repo_activity, "LIMIT", 2)
    pages["activity"] = [push(BASE, HEAD)]
    pages["runs"] = {"total_count": 3, "workflow_runs": [run(3), run(2, "cancelled")]}
    pages["runs", 2] = {"total_count": 3, "workflow_runs": [run(1, "failure", at=START)]}
    ticket = dict(state="open", created_at=START, updated_at=DURING, pr=False, bug=False)
    pages["issues"] = [dict(ticket, number=3), dict(ticket, number=2, pr=True, merged=False)]
    pages["issues", 2] = [dict(ticket, number=1, updated_at=START)]
    report = repo_activity.collect(SINCE, UNTIL)
    assert not report["incomplete"] and report["recovered"] == {"1": 3}
    assert [row["number"] for row in report["issues"]] == [3, 1]
    assert [row["number"] for row in report["prs"]] == [2]


@pytest.mark.parametrize("total, rows", [(2, [run(2)]), (3, []), (3, [run(3)]), (3, None)])
def test_an_inconsistent_second_page_keeps_only_trustworthy_observations(pages, monkeypatch, total, rows):
    monkeypatch.setattr(repo_activity, "LIMIT", 2)
    pages["activity"] = [push(BASE, HEAD)]
    pages["runs"] = {"total_count": 3, "workflow_runs": [run(4), run(3)]}
    pages["runs", 2] = {"total_count": total, "workflow_runs": rows}
    ticket = dict(state="open", created_at=START, updated_at=START, pr=False, bug=False)
    pages["issues"] = [dict(ticket, number=1), dict(ticket, number=2)]
    pages["issues", 2] = [dict(ticket, number=3, updated_at=DURING)]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["incomplete"] == ["issues", "prs", "runs"]
    assert [row["id"] for row in report["runs"]] == [4, 3]
    assert [row["number"] for row in report["issues"]] == [1, 2]


def test_full_pages_at_the_query_limit_do_not_imply_complete_history(pages, monkeypatch):
    monkeypatch.setattr(repo_activity, "MAX_PAGES", 1)
    monkeypatch.setattr(repo_activity, "LIMIT", 2)
    pages["activity"] = [push(BASE, HEAD)]
    pages["runs"] = {"total_count": 3, "workflow_runs": [run(3), run(2)]}
    ticket = dict(state="open", created_at=START, updated_at=START, pr=False, bug=False)
    pages["issues"] = [dict(ticket, number=1), dict(ticket, number=2)]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["incomplete"] == ["issues", "prs", "runs"]
    assert len(report["runs"]) == len(report["issues"]) == 2


def test_unexpected_nulls_and_types_are_not_successful_empty_checks(pages):
    pages["activity"] = [push(BASE, HEAD)]
    pages["issues"] = [
        dict(number=n, created_at=START, updated_at=DURING, state="open", pr=False, bug=value)
        for n, value in enumerate([None, "false", False], 1)
    ]
    pages["runs"] = {"total_count": None, "workflow_runs": []}
    pages["latest"] = [None, dict(run(2), path=None), run(3)]
    pages["releases"] = [dict(draft=None)]
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["incomplete"] == ["issues", "latest", "prs", "releases", "runs"]
    assert [row["number"] for row in report["issues"]] == [3]
    assert report["latest"]["ci.yml"]["id"] == 3


def test_demo_marker_is_read_from_the_commit_and_names_an_earlier_one_that_passed(pages):
    old = "d" * 40
    pages["activity"] = [push(BASE, HEAD)]
    pages["runs"] = [run(5, "failure"), run(4, sha=MID), run(3, sha=old), run(2, sha=BASE, branch="main")]
    pages["markers"] = {HEAD: "failure", old: "success", BASE: "success"}
    report = repo_activity.collect(SINCE, UNTIL)
    # MID passed CI and was never marked, and BASE was only checked on main.
    assert report["verified"] == {"state": "failure", "fallback": old} and not report["incomplete"]
    for found, state in (
        ("hand:success", None),
        ("hand:success failure success", "failure"),
        ("hand:failure success", "failure"),
    ):
        pages["markers"] = {HEAD: found, old: "hand:success"}
        assert repo_activity.collect(SINCE, UNTIL)["verified"] == {"state": state, "fallback": None}
    pages["markers"][HEAD] = "success"
    assert repo_activity.collect(SINCE, UNTIL)["verified"] == {"state": "success", "fallback": None}


@pytest.mark.parametrize("marker", ["private", OSError("private")])
def test_an_unreadable_demo_marker_is_missing_evidence(pages, marker):
    pages["activity"] = [push(BASE, HEAD)]
    pages["markers"] = {HEAD: marker}
    report = repo_activity.collect(SINCE, UNTIL)
    assert report["incomplete"] == ["verified"] and report["verified"]["state"] is None
    assert "private" not in json.dumps(report)


@pytest.mark.skipif(not shutil.which("jq"), reason="jq is not installed")
def test_the_filter_keeps_every_marker_in_order_and_says_who_wrote_it():
    def status(state, context="demo/verified", login="github-actions[bot]"):
        return {"state": state, "context": context, "creator": {"login": login}, "description": "private"}

    rows = [
        status("failure", login="somebody"),
        status("success", context="other"),
        {**status("success"), "creator": None},
        status("success"),
    ]
    command = ["jq", "-c", repo_activity.FIELDS["statuses"]]
    chosen = subprocess.run(
        command, input=json.dumps(rows).encode(), capture_output=True, check=True, timeout=5
    )
    assert json.loads(chosen.stdout) == [
        {"state": "failure", "own": False},
        {"state": "success", "own": False},
        {"state": "success", "own": True},
    ]
