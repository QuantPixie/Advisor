"""Inspect a pinned dev tree. Never check out in place or run tests against the developer's files."""

import io
import platform
import re
import subprocess
import tarfile
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from support import isolated_tools, site_check

DEV = "refs/remotes/origin/dev"
GROUPS = {
    "advisor/web/": "看板",
    "advisor/": "Advisor",
    "website/": "官网",
    "public_research/": "公开研究",
    "desktop/": "桌面端",
    "tests/": "测试",
    "docs/": "文档",
    "agent-guide/": "开发规范",
    ".github/": "GitHub",
}


def git(root, *args):
    return subprocess.run(
        ["git", "--no-optional-locks", "--no-replace-objects", *args],
        cwd=root,
        check=True,
        capture_output=True,
        timeout=90,
    ).stdout


def dev_sha(root):
    return git(root, "rev-parse", "--verify", DEV + "^{commit}").decode().strip()


def ancestor(root, base, head):
    if not re.fullmatch(r"[a-fA-F0-9]{7,40}", base):
        raise ValueError("expected a commit ID")
    base = git(root, "rev-parse", "--verify", base + "^{commit}").decode().strip()
    git(root, "merge-base", "--is-ancestor", base, head)
    return base


def changes(root, base, head):
    """Use a commit range, including old commits pushed during this window and equal timestamps."""
    base = ancestor(root, base, head)
    log = git(root, "log", "--format=%H %s", f"{base}..{head}").decode(errors="replace")
    commits = []
    for line in log.split("\n"):
        sha, _, title = line.partition(" ")
        if sha:
            commits.append({"sha": sha, "title": "".join(c for c in title if c.isprintable())[:180]})
    files = set()
    groups: Counter[str] = Counter()
    added = deleted = binary = 0
    diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--numstat", "-z", base, head)
    records = iter(diff.split(b"\0"))
    for record in records:
        if not record:
            continue
        plus, minus, name = record.split(b"\t", 2)
        if not name:  # Git separates the old and new names by NUL for a rename or copy.
            next(records)
            name = next(records)
        path = name.decode(errors="replace")
        files.add(path)
        groups[next((group for prefix, group in GROUPS.items() if path.startswith(prefix)), "其他")] += 1
        if plus == b"-":
            binary += 1
        else:
            added += int(plus)
            deleted += int(minus)
    return {
        "base": base,
        "commits": commits,
        "files": len(files),
        "groups": dict(groups.most_common()),
        "added": added,
        "deleted": deleted,
        "binary": binary,
    }, files


def snapshot(root, head, target):
    """No local .env, state, other branches, Git metadata or untracked files in the copy."""
    with tarfile.open(fileobj=io.BytesIO(git(root, "archive", "--format=tar", head))) as tree:
        if any(not (m.isfile() or m.isdir()) for m in tree):
            raise ValueError("links are not needed to inspect the repository")
        tree.extractall(target, filter="data")


def check(key, status, detail):
    return {"key": key, "status": status, "detail": detail}


def pytest_warnings(tree, log):
    """Keep the final count and up to five source locations, never the text or test parameters."""
    total = re.search(r"\b(\d+) warnings? in [\d.]+s\b", log)
    if not total:
        return {}
    sites = set()
    for name, line in re.findall(r"(?m)^ +([^\n]+\.py):(\d+): [\w.]+Warning:", log):
        path = Path(name)
        if path.is_relative_to(tree):
            path = path.relative_to(tree)
        if (
            re.fullmatch(r"(?:advisor|tests|paper_demo|public_research)/[\w/-]+\.py", path.as_posix())
            and (tree / path).is_file()
        ):
            sites.add(f"{path}:{line}")
    return {
        "warnings": int(total[1]),
        "warning_sites": sorted(sites)[:5],
        "python": platform.python_version(),
    }


def run_check(tree, key, command, timeout):
    """Run only the project's offline gates. Keep subprocess logs, paths and settings out of reports."""
    print(f"  {key}", flush=True)
    with TemporaryDirectory() as home:
        try:
            code, log = isolated_tools.run(
                ["uv", "run", "--offline", "--no-sync", *command],
                tree,
                isolated_tools.environment(tree, home),
                timeout,
            )
        except (OSError, subprocess.TimeoutExpired):
            return check(key, "unknown", "无法启动或超时，请检查本机环境")
    if code:
        if code != 1 or re.search(
            r"browserType\.launch:|Address already in use|PermissionError:|Failed to spawn:|"
            r"ModuleNotFoundError:|Operation not permitted",
            log,
        ):
            return check(key, "unknown", f"工具或依赖未就绪，退出码 {code}")
        # List only tracked source names. Test IDs, arguments and tracebacks can contain user data.
        names = re.findall(
            r"(?m)^(?:FAILED |ERROR |Would reformat: |Failed: | *--> )?"
            r"((?:advisor|tests|paper_demo|public_research)/[\w/-]+\.py)[: ]",
            log,
        )
        if key == "advisor-browser":
            names = ["tests/browser/" + n for n in re.findall(r"(?m)^Failed: ([\w-]+\.mjs)", log)]
        files = sorted({n for n in names if (tree / n).is_file()})[:3]
        return check(key, "fail", "、".join(files) or f"检查未通过，退出码 {code}")
    patterns = {"pytest": r"(\d+) passed\b", "advisor-browser": r"Browser checks: (\d+/\d+) passed"}
    if key in patterns:
        matched = re.search(patterns[key], log)
        if not matched:
            return check(key, "unknown", "未找到测试结果摘要")
        extra = pytest_warnings(tree, log) if key == "pytest" else {}
        suffix = f"，{extra['warnings']:,} 条警告" if extra else ""
        return check(key, "pass", matched[1] + " 项通过" + suffix) | extra
    return check(key, "pass", "通过")


def same_lock(root, tree, path):
    try:
        return (root / path).read_bytes() == (tree / path).read_bytes()
    except OSError:
        return False


def checks(root: Path, tree: Path, output: Path, base, head):
    if base:
        try:
            git(root, "diff", "--check", "--no-ext-diff", base, head)
            yield check("diff", "pass", "未发现新增空白错误或冲突标记")
        except subprocess.CalledProcessError as exc:
            yield check("diff", "fail" if exc.returncode == 2 else "unknown", "请复核 git diff --check")
    if not same_lock(root, tree, "uv.lock"):
        yield check("dependencies", "unknown", "Python 依赖锁不一致，请先匹配快照版本再运行本地测试")
        return
    targets = ["advisor", "paper_demo", "public_research", "tests"]
    yield run_check(tree, "ruff", ["ruff", "check", *targets], 180)
    yield run_check(tree, "format", ["ruff", "format", "--check", *targets], 180)
    yield run_check(tree, "mypy", ["mypy"], 360)
    yield run_check(tree, "pytest", ["pytest", "--tb=no"], 1800)
    modules = root / "website/node_modules"
    if not modules.is_dir() or not same_lock(root, tree, "website/package-lock.json"):
        for key in ("advisor-browser", "website-build", "website-browser"):
            yield check(key, "unknown", "缺少对应版本的网站依赖，请在匹配 dev 的官网目录运行 npm ci")
        return
    (tree / "website/node_modules").symlink_to(modules.resolve(), target_is_directory=True)
    yield run_check(tree, "advisor-browser", ["python", "tests/browser/run.py"], 1200)
    print("  website", flush=True)
    website = site_check.check(tree, output)
    yield from website
    if base and base != head and website[-1]["status"] == "pass":
        yield compare_home(root, tree, output, base)


def compare_home(root, tree, output, base):
    print("  compare homepage", flush=True)
    changed = None
    try:
        with TemporaryDirectory() as tmp:
            previous = Path(tmp)
            snapshot(root, base, previous)
            if same_lock(previous, tree, "website/package-lock.json"):
                modules = (tree / "website/node_modules").resolve()
                (previous / "website/node_modules").symlink_to(modules, target_is_directory=True)
                changed = site_check.compare(previous, output)
    except (ValueError, OSError, subprocess.SubprocessError, tarfile.TarError):
        pass
    if changed is None:
        return check("visual", "unknown", "无法用相同锁定依赖复现旧版首屏")
    n = len(site_check.PREVIEWS)
    detail = f"{n} 张中 {len(changed)} 张有变化，待审看" if changed else f"{n} 张首屏截图均与起点一致"
    return check("visual", "pass", detail) | {"changed": changed}
