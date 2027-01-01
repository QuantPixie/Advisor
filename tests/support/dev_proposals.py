"""Evidence for a human review. These rules describe possible work, never apply it."""

import json
import re

from support.dev_checks import check

FAILED = {"failure", "startup_failure", "timed_out", "action_required"}
LABELS = {
    "source": "本地 dev 快照",
    "dependencies": "本地测试依赖",
    "website-coverage": "官网测试入口",
    "recheck": "结束时的版本",
    "range": "变更范围",
    "ci": "dev 推送 CI",
    "mirror": "demo 同步工作流",
    "demo": "demo 分支",
    "ready": "可演示标记",
    "diff": "Git 差异",
    "ruff": "Ruff 代码检查",
    "format": "Ruff 格式",
    "mypy": "mypy 类型检查",
    "pytest": "Python 测试",
    "advisor-browser": "看板浏览器",
    "website-build": "官网与公开数据边界",
    "website-browser": "官网浏览器",
    "visual": "首屏对照",
}


def workflow_text(tree):
    """ci.yml without its comments."""
    text = (tree / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    return "\n".join(line.partition("#")[0] for line in text.splitlines())


def marks_demo(tree):
    """Whether this version's CI records on the commit how its checks ended. None if it cannot be read."""
    try:
        return bool(re.search(r"\bcontext=demo/verified\b", workflow_text(tree)))
    except (OSError, ValueError):
        return None


def readiness(activity):
    """demo moves before CI ends, so being in step with dev says nothing about being ready to show."""
    state, fallback = activity["verified"]["state"], activity["verified"]["fallback"]
    if "verified" in activity["incomplete"] or not activity["branches"].get("demo"):
        return check("ready", "unknown", "未能读取 demo 提交上的标记")
    # The run itself has to agree with the marker. latest is the run of dev's current commit.
    latest = activity["latest"].get("ci.yml")
    run = latest["conclusion"] if latest and latest["sha"] == activity["branches"]["demo"] else None
    if run in {"queued", "in_progress", "waiting", "requested", "pending"}:
        status, detail = "unknown", "CI 还没跑完，先不要演示"
    elif state == "success" and run in {None, "success"}:
        return check("ready", "pass", "CI 全部通过，可以演示")
    elif state == "success":
        # A run that was repeated and failed, or was stopped before it could write its own result.
        status = "fail" if run in FAILED else "unknown"
        detail = "标记与 CI 结论不一致，先不要演示"
    elif state:
        status, detail = "fail", "CI 有检查未通过，先不要演示"
    else:
        status, detail = "unknown", "提交上没有标记，按未验收处理"
    if fallback:
        detail += f"。最近可演示的提交是 {fallback[:8]}"
    return check("ready", status, detail) | {"fallback": fallback}


def tip_checks(activity, *, marked=False):
    for name, key in (("ci.yml", "ci"), ("demo.yml", "mirror")):
        run = activity["latest"].get(name)
        if "latest" in activity["incomplete"] or not run:
            yield check(key, "unknown", "未能确认当前 dev 提交对应的 push 运行")
        else:
            result = run["conclusion"]
            status = "pass" if result == "success" else "fail" if result in FAILED else "unknown"
            yield check(key, status, result) | {"run": run["id"]}
    branches = activity["branches"]
    if not all(branches.get(b) for b in ("dev", "demo")):
        yield check("demo", "unknown", "无法取得两个分支的当前版本")
    elif branches["demo"] == branches["dev"]:
        yield check("demo", "pass", "两个分支指向同一提交")
    else:
        yield check("demo", "fail", "两个分支指向不同提交，请复核同步进度")
    if marked:
        yield readiness(activity)


def npm_commands(workflow, scripts):
    """The workflow's text and that of every npm script it runs, directly or through another."""
    found, queue, seen = [], [workflow], set()
    while queue:
        found.append(text := queue.pop())
        for name in re.findall(r"\bnpm (?:run(?:-script)? )?([\w:-]+)", text):
            for key in ("pre" + name, name, "post" + name):
                if key in scripts and key not in seen:
                    seen.add(key)
                    queue.append(scripts[key])
    return "\n".join(found)


def website_gap(tree, files):
    """Only claim what this project's CI file and the npm scripts it runs show directly."""
    if not any(path.startswith(("website/", "advisor/web/")) for path in files):
        return False
    package = tree / "website/package.json"
    try:
        scripts = json.loads(package.read_text(encoding="utf-8"))["scripts"]
        workflow = workflow_text(tree)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(scripts, dict) or not all(isinstance(v, str) for v in scripts.values()):
        return None
    return bool(scripts.get("test:browser")) and "tests/browser.mjs" not in npm_commands(workflow, scripts)


def proposals(report):
    """Produce stable, deduplicated review items with a concrete acceptance test each."""
    items = []
    activity = report["github"]

    def add(key, priority, title, why, accept, runs=()):
        items.append(
            {
                "id": key,
                "priority": priority,
                "title": title,
                "evidence": why,
                "acceptance": accept,
                "runs": list(runs),
            }
        )

    ci_failed = any(row["key"] == "ci" and row["status"] == "fail" for row in report["checks"])
    for row in report["checks"]:
        if row["status"] == "fail":
            key = row["key"]
            if key == "ready" and ci_failed:
                continue  # The marker repeats what the failed run says.
            add(
                key,
                "P0" if key != "demo" else "P1",
                "复核" + LABELS[key],
                row["detail"],
                "在本地 Worker 上重放官网浏览器用例，确认修复后中英文、桌面和手机均通过。"
                if key == "website-browser"
                else "在同一提交复现，修复后重跑此项并保留通过记录。",
                [row["run"]] if row.get("run") else [],
            )
    missing = [LABELS[c["key"]] for c in report["checks"] if c["status"] in {"unknown", "skipped"}]
    missing.extend(activity["incomplete"])
    if missing:
        add(
            "coverage",
            "P1",
            "补齐缺失的巡检证据",
            "、".join(missing),
            "核对 dev 本地引用、gh 只读权限与锁定依赖，重跑后各项均有可验证结果。",
        )

    runs = activity["runs"]
    current = {row.get("run") for row in report["checks"]}
    unresolved = [
        r["id"]
        for r in runs
        if r["conclusion"] in FAILED and r["id"] not in current and str(r["id"]) not in activity["recovered"]
    ]
    if unresolved:
        add(
            "previous-failures",
            "P1",
            "核实尚无后续通过记录的工作流",
            f"本期有 {len(unresolved)} 次其他失败，未找到同一分支、事件和工作流的后续成功记录。",
            "逐项确认分支、触发方式和失败步骤。记录复核结果或修复提交，避免重复发布。",
            unresolved,
        )
    mirrored = {
        r["sha"]: r["id"]
        for r in runs
        if r["branch"] == "dev"
        and r["event"] == "push"
        and r["workflow"] == "demo.yml"
        and r["conclusion"] == "success"
    }
    pairs = [
        (r["id"], mirrored[r["sha"]])
        for r in runs
        if r["branch"] == "dev"
        and r["event"] == "push"
        and r["workflow"] == "ci.yml"
        and r["conclusion"] in FAILED
        and r["sha"] in mirrored
    ]
    if pairs and report.get("demo_marked") is False:
        add(
            "demo-readiness",
            "P1",
            "区分 demo 已同步与通过验收",
            f"{len(pairs)} 次 dev CI 失败时，同一提交的分支同步成功。同步成功无法证明网站已部署。",
            "用失败和恢复两组提交验收。保留快速同步，仅在对应提交 CI 通过后标记可演示。",
            [item for pair in pairs for item in pair],
        )

    if report["website_gap"]:
        add(
            "website-ci",
            "P1",
            "让官网交互测试覆盖前端改动",
            "前端有变更。ci.yml 和它调用的 npm 脚本都没有运行 tests/browser.mjs。",
            "在独立本地 Worker 上验证双语、明暗主题、桌面和手机。在测试副本中破坏教程入口应能检出。",
        )
    for row in report["checks"]:
        if row["key"] == "pytest" and row.get("warnings"):
            locations = "、".join(row["warning_sites"])
            add(
                "python-warnings",
                "P2",
                "核对本地与 CI 的 Python 警告",
                f"本地 Python {row['python']} 通过测试，记录到 {row['warnings']:,} 条警告。"
                + (f"涉及 {locations}。" if locations else ""),
                "用 CI 的 Python 补丁版本复核同一组用例，归并重复项，区分环境差异和代码回归。",
            )
        if row["key"] == "visual" and row.get("changed"):
            add(
                "visual-review",
                "P2",
                "审看首屏变化",
                "、".join(name.removesuffix("-home.png") for name in row["changed"]),
                "对照报告中的前后截图，核实品牌标记、主标题和入口的变化符合设计意图。",
            )
    for issue in activity["issues"]:
        if issue["state"] == "open":
            add(
                f"issue-{issue['number']}",
                "P1" if issue["bug"] else "P2",
                f"复核 Issue #{issue['number']}",
                "本期新增或更新，仍处于开放状态。",
                "核对预期行为，在隔离数据上复现并给出可验证的回归用例。",
            )
    if report["prompts_changed"]:
        add(
            "prompt-regression",
            "P2",
            "为提示词改动附上前后对照",
            "本期修改了模型提示词。常规代码测试无法衡量新旧回答质量。",
            "使用同一组虚构案例和已有的两版答案，核对 promptcheck 的 regressions、漏报和缺答。"
            "没有答案时标为待评估，调用真实模型须单独授权。",
        )
    return sorted(items, key=lambda item: item["priority"])
