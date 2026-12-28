"""Run the website's two existing suites in a caller-provided clean archive."""

import re
import shutil
import subprocess
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

from support import isolated_tools

# This checkout serves the site, so that an earlier commit without the file can be inspected too.
_WORKER = Path(__file__).resolve().parents[2] / "website/tests/local.mjs"
_VIEWS = tuple(product((1440, 390), ("en", "zh"), ("dark", "light")))
PREVIEWS = [f"{width}-{lang}-{theme}-home.png" for width, lang, theme in _VIEWS]


def failure_detail(site: Path, log: str, message: str) -> str:
    """Point at the first local test frame without copying paths, URLs or assertion text."""
    prefix = rf"(?:{re.escape(str(site))}|{re.escape(site.as_uri())})/"
    for name, line in re.findall(prefix + r"(tests/[\w.-]+\.mjs):([1-9]\d{0,6}):\d+", log):
        if (site / name).is_file() and not (site / name).is_symlink():
            return f"{message} · website/{name}:{line}"
    return message


def check(root: Path, output: Path) -> list[dict]:
    """Only the eight fictional homepage previews and fixed summaries may leave the scratch directory."""
    root = root.resolve()
    site = root / "website"
    build = {"key": "website-build", "status": "unknown", "detail": "缺少官网离线依赖"}
    browser = {"key": "website-browser", "status": "skipped", "detail": "官网构建未通过，跳过浏览器检查"}
    results = [build, browser]
    if not (site / "node_modules").is_dir():
        return results

    current = build
    try:
        with TemporaryDirectory() as home:
            env = isolated_tools.environment(root, home)
            code, log = isolated_tools.run(["npm", "test"], site, env, 180)
            if code:
                if re.search(r"ERR_MODULE_NOT_FOUND|MODULE_NOT_FOUND|EBADENGINE", log):
                    build.update(status="unknown", detail="请检查 Node.js 版本和官网依赖")
                else:
                    build.update(
                        status="fail", detail=failure_detail(site, log, "官网构建或公开数据边界测试未通过")
                    )
                return results
            build.update(status="pass", detail="双语官网构建与公开数据边界测试通过")
            current = browser
            shots = Path(home) / "previews"
            env["SCREENSHOTS"] = str(shots)
            code, log = isolated_tools.run(
                ["node", str(_WORKER), "npm", "run", "test:browser"], site, env, 600
            )
            if code:
                if re.search(r"listen (EPERM|EACCES)|browserType.launch:|spawn (npm|uv) ENOENT", log):
                    browser.update(status="unknown", detail="请检查回环端口权限、Chromium 和本地依赖")
                else:
                    browser.update(
                        status="fail", detail=failure_detail(site, log, "本地 Worker 或浏览器测试未通过")
                    )
                return results
            summary = re.search(r"chromium checked ([1-9][0-9]{0,3}) viewport sizes", log)
            complete = all(f"Checked {w} {lang} {theme}" in log for w, lang, theme in _VIEWS)
            files = [shots / name for name in PREVIEWS]
            if not summary or not complete or any(p.is_symlink() or not p.is_file() for p in files):
                browser.update(status="unknown", detail="缺少浏览器测试摘要或首页截图")
                return results
            destination = output / "screenshots"
            destination.mkdir(parents=True)
            for path in files:
                shutil.copyfile(path, destination / path.name)
            browser.update(
                status="pass",
                detail=f"中英文、明暗主题、{summary[1]} 种宽度、动效、无障碍和只读演示通过",
            )
    except subprocess.TimeoutExpired:
        current.update(status="unknown", detail="检查超时，未能确认结果")
    except OSError:
        current.update(status="unknown", detail="无法启动本地检查或保存结果")
    return results


def compare(previous: Path, output: Path) -> list[str] | None:
    """Build the earlier homepage with the same Chromium. A changed image needs a look, not a failure."""
    site = previous / "website"
    with TemporaryDirectory() as home:
        env = isolated_tools.environment(previous, home)
        shots = Path(home) / "previews"
        env["SCREENSHOTS"] = str(shots)
        for cmd in (["npm", "run", "build"], ["node", str(_WORKER)]):
            code, _ = isolated_tools.run(cmd, site, env, 180)
            if code:
                return None
        if any((shots / name).is_symlink() or not (shots / name).is_file() for name in PREVIEWS):
            return None
        changed = [
            name
            for name in PREVIEWS
            if (shots / name).read_bytes() != (output / "screenshots" / name).read_bytes()
        ]
        if changed:
            before = output / "previous"
            before.mkdir()
            for name in changed:
                shutil.copyfile(shots / name, before / name)
        return changed
