"""One portable HTML file. All evidence stays local until a reader opens a GitHub link."""

from base64 import b64encode
from datetime import datetime
from html import escape
from pathlib import Path

from support.dev_proposals import FAILED, LABELS

REPO = "https://github.com/QuantPixie/Advisor"
STATUS = {"pass": "通过", "fail": "未通过", "unknown": "待核实", "skipped": "已跳过", "partial": "不完整"}


def link(path, text):
    return f'<a href="{REPO}/{escape(path)}">{escape(text)}</a>'


def run_link(number):
    return link(f"actions/runs/{number}", f"#{number}")


def data_image(path):
    kind = "svg+xml" if path.suffix == ".svg" else "png"
    return f"data:image/{kind};base64," + b64encode(path.read_bytes()).decode("ascii")


def gallery(output):
    views = []
    for lang, language in (("zh", "中文"), ("en", "英文")):
        for theme, tone in (("light", "浅色"), ("dark", "深色")):
            images = []
            for width in (1440, 390):
                pic = output / "screenshots" / f"{width}-{lang}-{theme}-home.png"
                if pic.is_file():
                    alt = f"{language}首页 · {tone} · {width}px"
                    previous = output / "previous" / pic.name
                    current = f'<img alt="{alt}" loading="lazy" src="{data_image(pic)}">'
                    if previous.is_file():
                        current = (
                            f'<div>起点 · {width}px<img alt="起点 · {alt}" loading="lazy" '
                            f'src="{data_image(previous)}">当前 · {width}px{current}</div>'
                        )
                    images.append(current)
            if images:
                views.append(f'<h3>{language} · {tone}</h3><div class="views">{"".join(images)}</div>')
    if not views:
        return ""
    return f"<details><summary>官网首屏 · 本地构建</summary>{''.join(views)}</details>"


def write(report, output):
    github = report["github"]
    delta = report["changes"]
    runs = github["runs"]
    success = sum(r["conclusion"] == "success" for r in runs)
    recovered = github["recovered"]
    failures = []
    for run in runs:
        if run["conclusion"] not in FAILED:
            continue
        later = recovered.get(str(run["id"]))
        follow = "后续通过 " + run_link(later) if later else "暂未确认后续通过"
        failures.append(
            f"<li>{escape(run['branch'])} · {escape(run['workflow'])} · {run_link(run['id'])} → {follow}</li>"
        )
    partial = set(github["incomplete"])

    def count(key):
        return "待核实" if key in partial or "offline" in partial else len(github[key])

    commits = diff = groups = ""
    if delta is not None:
        base, head = delta["base"], report["head"]
        diff = link(f"compare/{base}...{head}", f"{base[:8]} → {head[:8]}")
        groups = " · ".join(f"{name} {n}" for name, n in delta["groups"].items())
        for c in delta["commits"]:
            commits += f"<li>{link('commit/' + c['sha'], c['sha'][:8])} {escape(c['title'])}</li>"

    by_id = {run["id"]: run for run in runs}
    cards = []
    for item in report["proposals"]:
        numbers = item["runs"]
        refs = " ".join(map(run_link, numbers))
        if item["id"] == "demo-readiness":
            refs = "".join(
                f"<span>{by_id[ci]['sha'][:8]} · {link(f'actions/runs/{ci}', 'CI 失败')} / "
                f"{link(f'actions/runs/{demo}', '同步成功')}</span>"
                for ci, demo in zip(numbers[::2], numbers[1::2], strict=True)
            )
        if refs:
            refs = f'<p class="refs">{refs}</p>'
        title = escape(item["title"])
        if item["id"].startswith("issue-"):
            title = link("issues/" + item["id"].split("-")[1], item["title"])
        cards.append(
            f'<article><b class="{item["priority"]}">{item["priority"]}</b><div><h3>{title}</h3>'
            f"<p>{escape(item['evidence'])}</p>{refs}"
            f"<p><strong>验收</strong> {escape(item['acceptance'])}</p>"
            "</div></article>"
        )
    rows = []
    for row in report["checks"]:
        title, status = LABELS[row["key"]], row["status"]
        ref = run_link(row["run"]) if row.get("run") else ""
        rows.append(
            f'<li><span>{title}</span><strong class="{status}">{STATUS[status]}</strong>'
            f"<span>{escape(row['detail'])} {ref}</span></li>"
        )

    branches = " · ".join(
        link("commit/" + sha, f"{name} {sha[:8]}") for name, sha in github["branches"].items()
    )
    # Being in step with dev and being ready to show are two facts. Say both, next to each other.
    demo = ""
    if sha := github["branches"].get("demo"):
        by_key = {row["key"]: row for row in report["checks"]}
        synced = "已同步到 dev" if by_key.get("demo", {}).get("status") == "pass" else "尚未同步到 dev"
        ready = by_key.get("ready", {"status": "unknown", "detail": "还没有验收标记，请对照 CI 结果"})
        verdict = escape(ready["detail"])
        if fallback := ready.get("fallback"):
            verdict = verdict.replace(fallback[:8], link("commit/" + fallback, fallback[:8]))
        demo = (
            f'<p class="demo"><b>demo</b> {link("commit/" + sha, sha[:8])} <span>{synced}</span>'
            f'<strong class="{ready["status"]}">{verdict}</strong></p>'
        )
    changes = []
    for item in github["releases"]:
        tag = item["tag"]
        kind = "预览版" if item["prerelease"] else "正式版"
        changes.append(f"<li>{link('releases/tag/' + tag, tag)} · {kind} · {item['assets']} 个附件</li>")
    for key, kind, path in [("issues", "Issue", "issues"), ("prs", "PR", "pull")]:
        for item in github[key]:
            number = item["number"]
            action = "新增" if item["new"] else "更新"
            changes.append(
                f"<li>{link(f'{path}/{number}', f'{kind} #{number}')} · {action} · {item['state']}</li>"
            )
    since, until = (datetime.fromisoformat(report[k]) for k in ("since", "until"))
    end = until.strftime("%m-%d %H:%M" if since.year == until.year else "%Y-%m-%d %H:%M")
    period = f"{since:%Y-%m-%d %H:%M} — {end}"
    status = report["status"]
    label = "指定基线" if report["explicit_base"] else "按 dev 推送统计"
    missing = " · 缺少完整数据 " + escape(", ".join(sorted(partial))) if partial else ""
    icon = Path(__file__).resolve().parents[2] / "website/assets/mark.svg"
    brand = f'<img src="{data_image(icon)}" alt="">' if icon.is_file() else ""
    style = Path(__file__).with_name("dev_report.css").read_text(encoding="utf-8")
    actions = f"{success}/{len(runs)}" if isinstance(count("runs"), int) else "待核实"
    history = f"失败后恢复 {len(recovered)} 次" if recovered else "未记录恢复"
    if actions == "待核实":
        history = "覆盖不完整"
    elif not runs:
        actions, history = "0", "本期无运行"
    elif success == len(runs):
        history = "全部通过"
    elif extra := len(runs) - success - len(recovered):
        history = f"已恢复 {len(recovered)} · 其他 {extra}"
    html = f"""<!doctype html><html lang="zh-Hans"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy"
content="default-src 'none'; img-src data:; style-src 'unsafe-inline'">
<title>QuantPixie · dev 巡检 · {period}</title><style>{style}</style>
<header>{brand}QuantPixie <span>Advisor / dev</span></header>
<main><h1>开发巡检 <small class="{status}">本轮检查{STATUS[status]}</small></h1>
<p class="period">{period} <span>· 纽约时间</span>{missing}</p>
{demo}
<div class="metrics">
<div>纳入提交<b>{len(delta["commits"]) if delta else "—"}</b>{label}</div>
<div>变更文件<b>{delta["files"] if delta else "—"}</b>
{f"+{delta['added']:,} / −{delta['deleted']:,} 行" if delta else "范围待核实"}</div>
<div>期间 Actions 通过<b>{actions}</b>{history}</div>
<div>Issue / PR 变动<b>{count("issues")} / {count("prs")}</b>含新增与更新</div>
</div>
<h2>待审提案 · {len(cards)}</h2>{"".join(cards) or "<p>没有触发提案规则。</p>"}
<h2>当前版本</h2><p>{branches or "远端分支未核实"}</p>
<ul class="checks">{"".join(rows)}</ul>
{gallery(output)}
<h2>期间记录</h2><p>{diff}</p><p>{groups}</p>
<ul>{"".join(failures + changes)}</ul>
{f"<details><summary>查看提交</summary><ul>{commits}</ul></details>" if commits else ""}
</main><footer>本地只读报告 · 提案由规则生成 · 未执行发布、交易或模型调用</footer></html>"""
    (output / "report.html").write_text(html, encoding="utf-8")
