"""Run one local, read-only review of QuantPixie/Advisor. See CONTRIBUTING.md."""

import argparse
import json
import re
import subprocess
import tarfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from zoneinfo import ZoneInfo

from support import dev_checks, dev_proposals, dev_report, repo_activity

ROOT = Path(__file__).resolve().parents[1]
NY = ZoneInfo("America/New_York")
LOCAL_ERRORS = (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError)


def since_time(value):
    """A New York calendar date, or an unambiguous timestamp."""
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            at = datetime.combine(date.fromisoformat(value), datetime.min.time(), NY)
        else:
            at = datetime.fromisoformat(value)
        if at.tzinfo is None or at.microsecond:
            raise ValueError
        return at.astimezone(UTC)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("use YYYY-MM-DD or a whole second with UTC offset") from exc


def inspect(root, output, since, until, *, base=None, offline=False, pinned=None):
    activity: dict
    if offline:
        activity = {
            "branches": {},
            "issues": [],
            "prs": [],
            "runs": [],
            "base": None,
            "latest": {},
            "recovered": {},
            "verified": {"state": None, "fallback": None},
            "releases": [],
            "incomplete": ["offline"],
        }
    else:
        activity = repo_activity.collect(since, until)
    checks: list[dict] = []
    report: dict = {
        "since": since.astimezone(NY).isoformat(),
        "until": until.astimezone(NY).isoformat(),
        "github": activity,
        "head": None,
        "changes": None,
        "checks": checks,
        "website_gap": False,
        "prompts_changed": False,
        "demo_marked": None,
        "explicit_base": bool(base),
    }
    try:
        tip = dev_checks.dev_sha(root)
        head = report["head"] = dev_checks.ancestor(root, pinned, tip) if offline and pinned else tip
        remote = activity["branches"].get("dev")
        if remote and head != remote:
            checks.append(
                dev_checks.check("source", "unknown", "origin/dev 与线上不同，请先 git fetch origin dev")
            )
        else:
            with TemporaryDirectory() as tmp:
                tree = Path(tmp)
                dev_checks.snapshot(root, head, tree)
                checks.append(dev_checks.check("source", "pass", "已锁定 " + head[:8]))
                report["demo_marked"] = dev_proposals.marks_demo(tree)
                start = base or activity["base"]
                resolved = None
                try:
                    if not start:
                        raise ValueError
                    delta, files = dev_checks.changes(root, start, head)
                except LOCAL_ERRORS:
                    checks.append(
                        dev_checks.check("range", "unknown", "请检查 Git 历史或指定可验证的 --base")
                    )
                else:
                    report["changes"] = delta
                    resolved = delta["base"]
                    report["website_gap"] = dev_proposals.website_gap(tree, files)
                    if report["website_gap"] is None:
                        checks.append(dev_checks.check("website-coverage", "unknown", "无法解析官网检查配置"))
                    report["prompts_changed"] = "advisor/prompts.py" in files
                checks.extend(dev_checks.checks(root, tree, output, resolved, head))
    except LOCAL_ERRORS:
        checks.append(
            dev_checks.check(
                "dependencies" if checks else "source", "unknown", "本地检查未完成，请核对 Git 引用和锁定依赖"
            )
        )
    if not offline:
        # CI may finish during the local suites. Recheck the original window, never mix two tips.
        if report["changes"] and datetime.now(UTC) - until > timedelta(minutes=1):
            updated = repo_activity.collect(since, until)
            if updated["branches"].get("dev") == report["head"]:
                activity = report["github"] = updated
            else:
                checks.append(dev_checks.check("recheck", "unknown", "结束时未能确认 dev 仍是本次版本"))
        checks[:0] = dev_proposals.tip_checks(activity, marked=report["demo_marked"])
    report["proposals"] = dev_proposals.proposals(report)
    statuses = {row["status"] for row in checks}
    incomplete = activity["incomplete"] or statuses - {"pass", "fail"}
    report["status"] = "fail" if "fail" in statuses else "partial" if incomplete else "pass"
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--since", type=since_time, help="New York date or ISO timestamp (default: past 24 h)"
    )
    parser.add_argument("--base", help="override the start of the Git diff with an ancestor commit ID")
    parser.add_argument("--head", help="offline only: replay an earlier commit on origin/dev")
    parser.add_argument(
        "--offline", action="store_true", help="skip GitHub and use local origin/dev with --base"
    )
    parser.add_argument(
        "--output", type=Path, default=Path.home() / "QuantPixie-Reports", help="reports folder"
    )
    args = parser.parse_args()
    until = datetime.now(UTC).replace(microsecond=0)
    since = args.since or until - timedelta(hours=24)
    if since >= until:
        parser.error("--since must be in the past")
    if args.offline and not args.base:
        parser.error("--offline requires --base")
    if args.head and not args.offline:
        parser.error("--head requires --offline")
    parent = args.output.expanduser().resolve()
    if parent.is_relative_to(ROOT):
        parser.error("choose a reports folder outside this checkout")
    parent.mkdir(exist_ok=True, parents=True, mode=0o700)
    output = Path(mkdtemp(prefix=until.strftime("dev-%Y%m%dT%H%M%SZ-"), dir=parent))
    print(f"QuantPixie · dev  {output}", flush=True)
    report = inspect(ROOT, output, since, until, base=args.base, offline=args.offline, pinned=args.head)
    (output / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    dev_report.write(report, output)
    print(f"{report['status']} · {len(report['proposals'])} 条提案 · {output / 'report.html'}")
    for item in report["proposals"]:
        print(item["priority"], item["title"])
    return {"pass": 0, "fail": 1, "partial": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
