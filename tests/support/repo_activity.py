"""Read public Advisor metadata. A missing source must not look like a quiet day."""

import json
import re
import subprocess
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

LIMIT = 100
MAX_PAGES = 10  # Filtered Actions searches stop at 1,000 runs.
# Project inside gh. No issue text, user details, commit messages or logs reach the report.
FIELDS = {
    "branches": "map({name,sha:.commit.sha})",
    "activity": "map({ref,activity_type,before,after,timestamp})",
    "issues": """map({number,state,created_at,updated_at,pr:has("pull_request"),
                 merged:(.pull_request.merged_at != null),bug:any(.labels[]; .name=="bug")})""",
    "actions/runs": """{total_count,workflow_runs:[.workflow_runs[] |
                      {id,path,event,head_branch,head_sha,status,conclusion,created_at,
                       pr:.pull_requests[0].number}]}""",
    "releases": "map({tag_name,published_at,draft,prerelease,assets:(.assets|length)})",
    "statuses": """map(select(.context=="demo/verified")
                   | {state,own:(.creator.login=="github-actions[bot]")})""",
}


def _page(path, **params):
    query = urlencode({"per_page": LIMIT, **params})
    command = [
        "gh",
        "api",
        "--hostname",
        "github.com",
        "--method",
        "GET",
        f"repos/QuantPixie/Advisor/{path}?{query}",
        "--jq",
        FIELDS["statuses" if path.startswith("commits/") else path],
    ]
    result = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=20,
        check=True,
    )
    page = json.loads(result.stdout)
    if not isinstance(page, dict if path == "actions/runs" else list):
        raise ValueError
    return page


def _time(value):
    at = datetime.fromisoformat(value)
    if at.tzinfo is None:
        raise ValueError
    return at.astimezone(UTC)


def _iso(instant):
    return instant.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _name(value, pattern=r"[a-zA-Z0-9_./+-]{1,255}"):
    if not re.fullmatch(pattern, value):
        raise ValueError
    return value


def _sha(value):
    return _name(value, r"(?!0{40})[0-9a-f]{40}")


def _number(value, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError
    return value


def _flag(value):
    if type(value) is not bool:
        raise ValueError
    return value


def _base(head, since, until):
    # Walk the actual ref movements newest first. Several commits can arrive in one push.
    rows = _page("activity", ref="refs/heads/dev")
    for row in rows:
        if row["ref"] != "refs/heads/dev":
            continue
        at = _time(row["timestamp"])
        if row["after"] != head or at >= until:
            raise ValueError  # Ref moved during inspection, or the history has a gap.
        if at < since:
            return head
        if row["activity_type"] not in {"push", "pr_merge", "merge_queue_merge"}:
            raise ValueError
        head = _sha(row["before"])
    if len(rows) >= LIMIT:
        raise ValueError
    return head


def _run(row, at):
    state = row["conclusion"]
    if state is None:
        state = _name(row["status"], "queued|in_progress|waiting|requested|pending")
    workflow = _name(row["path"]).removeprefix(".github/workflows/")
    return {
        "id": row["id"],
        "workflow": _name(workflow, r"[\w.-]+\.ya?ml"),
        "event": _name(row["event"], "[a-z_]+"),
        "branch": _name(row["head_branch"]),
        "sha": _sha(row["head_sha"]),
        "conclusion": _name(state, "[a-z_]+"),
        "at": _iso(at),
    }


def _marker(sha):
    """The newest marker on this commit, or None. A success somebody wrote by hand is passed over, and
    so cannot hide what a workflow wrote. The login does not say which workflow it was."""
    for row in _page(f"commits/{sha}/statuses"):  # newest first
        state = _name(row["state"], "success|failure|error|pending")
        if _flag(row["own"]) or state != "success":
            return state
    return None


def collect(since: datetime, until: datetime) -> dict:
    """Current branch tips and dev push checks, plus activity during [since, until)."""
    if not all(isinstance(d, datetime) and d.tzinfo for d in (since, until)) or since >= until:
        raise ValueError("Expected an increasing, timezone-aware interval")
    branches, issues, prs, releases, runs, recovered = {}, [], [], [], [], {}
    latest: dict[str, dict | None] = {"ci.yml": None, "demo.yml": None}
    base = None
    incomplete: set[str] = set()

    @contextmanager
    def reading(*parts):
        try:
            yield
        except (OSError, subprocess.SubprocessError, KeyError, ValueError, TypeError, OverflowError):
            incomplete.update(parts)

    def pages(part, **query):
        # Keep previous pages on failure. A changed count, repeated ID or newer next
        # page means the collection shifted and a numbered page may have skipped data.
        tickets = part == "issues"
        parts = ("issues", "prs") if tickets else (part,)
        seen: set[int] = set()
        total = oldest = None
        with reading(*parts):
            for number in range(1, MAX_PAGES + 1):
                rows = _page("issues" if tickets else "actions/runs", page=number, **query)
                if not tickets:
                    count = _number(rows["total_count"], minimum=0)
                    if total is not None and total != count:
                        raise ValueError
                    total, rows = count, rows["workflow_runs"]
                if not isinstance(rows, list) or len(rows) > LIMIT:
                    raise ValueError
                if total is not None and len(seen) + len(rows) > total:
                    raise ValueError
                boundary = oldest
                for row in rows:
                    with reading(*parts):
                        key = _number(row["number" if tickets else "id"])
                        at = _time(row["updated_at" if tickets else "created_at"])
                        if key in seen or (boundary and at > boundary):
                            incomplete.update(parts)
                            return
                        seen.add(key)
                        oldest = min(oldest, at) if oldest else at
                        yield row, at
                if len(seen) == total or (tickets and len(rows) < LIMIT):
                    return
                if len(rows) < LIMIT:
                    break
            incomplete.update(parts)

    with reading("branches"):
        for row in _page("branches"):
            with reading("branches"):
                if row["name"] in {"dev", "main", "demo"}:
                    branches[row["name"]] = _sha(row["sha"])
        if len(branches) != 3:
            incomplete.add("branches")
    head = branches.get("dev")
    if head:
        with reading("base"):
            base = _base(head, since, until)
    else:
        incomplete.update(("base", "latest"))

    # GitHub's issues feed includes PRs. Allow for an exclusive server-side lower bound.
    lower = _iso(since - timedelta(seconds=1))
    for row, at in pages("issues", state="all", since=lower, sort="updated", direction="desc"):
        if since <= at < until:
            with reading("issues", "prs"):
                item = {
                    "number": row["number"],
                    "state": _name(row["state"], "open|closed"),
                    "new": since <= _time(row["created_at"]) < until,
                }
                if _flag(row["pr"]):
                    prs.append(item | {"state": "merged" if _flag(row["merged"]) else item["state"]})
                else:
                    issues.append(item | {"bug": _flag(row["bug"])})

    def actions(part, **query):
        parsed = []
        for row, at in pages(part, **query):
            with reading(part):
                if part == "runs" and not since <= at < until:
                    continue
                run = _run(row, at)
                pr = row.get("pr") if run["event"] == "pull_request" else None
                parsed.append((run, _number(pr) if pr is not None else None))
        return sorted(parsed, key=lambda pair: (pair[0]["at"], pair[0]["id"]), reverse=True)

    successes = {}
    for run, pr in actions("runs", created=f"{_iso(since)}..{_iso(until)}"):
        runs.append(run)
        # Pair a failure with the first later success on the same check and ref.
        if run["event"] != "push" and pr is None:
            continue
        key = run["workflow"], run["event"], run["branch"], pr
        if run["conclusion"] == "success":
            successes[key] = run["id"]
        elif run["conclusion"] in {"failure", "timed_out", "startup_failure"} and key in successes:
            recovered[str(run["id"])] = successes[key]

    # The current head may predate the window, or be shared with main and a release tag.
    pushed = any(run["branch"] == "dev" and run["event"] == "push" for run in runs)
    if head:
        for run, _ in actions("latest", branch="dev", event="push", head_sha=head):
            if (run["branch"], run["event"], run["sha"]) != ("dev", "push", head):
                continue
            pushed = pushed or since <= _time(run["at"]) < until
            name = run["workflow"]
            if name in latest:
                latest[name] = latest[name] or run

    verified: dict[str, str | None] = {"state": None, "fallback": None}
    if demo := branches.get("demo"):
        with reading("verified"):
            verified["state"] = _marker(demo)
            if verified["state"] != "success":
                # Something to show in the meantime. Only a commit CI marked itself will do.
                passed = (
                    run["sha"]
                    for run in runs
                    if (run["workflow"], run["branch"], run["conclusion"]) == ("ci.yml", "dev", "success")
                )
                for sha in [sha for sha in dict.fromkeys(passed) if sha != demo][:5]:
                    if _marker(sha) == "success":
                        verified["fallback"] = sha
                        break

    if pushed and base == head:
        # A push was observed despite a quiet activity feed. Its parent is unknown.
        base = None
        incomplete.add("base")

    with reading("releases"):
        rows = _page("releases")
        if len(rows) >= LIMIT:
            incomplete.add("releases")
        for row in rows:
            if not _flag(row["draft"]) and since <= _time(row["published_at"]) < until:
                releases.append(
                    {
                        "tag": _name(row["tag_name"]),
                        "prerelease": _flag(row["prerelease"]),
                        "assets": _number(row["assets"], minimum=0),
                    }
                )
    return {
        "branches": branches,
        "base": base,
        "issues": issues,
        "prs": prs,
        "runs": runs,
        "latest": latest,
        "recovered": recovered,
        "verified": verified,
        "releases": releases,
        "incomplete": sorted(incomplete),
    }
