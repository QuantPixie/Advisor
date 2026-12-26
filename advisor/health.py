"""One heartbeat from the event loop. A separate, optional timer checks it without opening the store."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import alert_calendar, wording
from .util import market_day

INTERVAL = 15
STALE = 60
LATE = 300
LOOPS = ("market", "plan", "triage")
HEARTBEAT = "advisor-health.json"


def _save(path: Path, value: dict) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False, encoding="utf-8", mode="w") as staged:
        try:
            json.dump(value, staged)
            staged.close()
            os.replace(staged.name, path)
        finally:
            Path(staged.name).unlink(missing_ok=True)


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class Heartbeat:
    def __init__(self, directory: Path) -> None:
        self.path = directory / HEARTBEAT
        self.healthy = _read(self.path).get("healthy")
        if type(self.healthy) is not int or not 0 < self.healthy <= time.time():
            self.healthy = None
        self.due = dict.fromkeys(LOOPS, time.monotonic())
        self.starting = set(LOOPS)

    def begin(self, name: str) -> None:
        # Woken early? Count a stall from now. Repeated failures must not move the deadline.
        if name in self.due:
            self.due[name] = min(self.due[name], time.monotonic())

    def completed(self, name: str, delay: float) -> None:
        if name in self.due:
            self.starting.discard(name)
            self.due[name] = time.monotonic() + delay

    def write(self) -> None:
        now = time.monotonic()
        late = [name for name, due in self.due.items() if now - due > LATE]
        state = late[0] if late else "starting" if self.starting else "ok"
        stamp = int(time.time())
        if state == "ok":
            self.healthy = stamp
        try:
            _save(self.path, {"at": stamp, "state": state, "healthy": self.healthy})
        except OSError:
            logging.getLogger("advisor").warning("Unable to write service heartbeat")


def check(directory: Path, *, desktop: bool = False) -> int:
    pulse = _read(directory / HEARTBEAT)
    at, state = pulse.get("at"), pulse.get("state")
    if type(at) is not int or not 0 <= time.time() - at <= STALE:
        state = "missing"
    if state == "starting":
        return 0  # never signal recovery before all three loops have made progress
    marker = directory / "advisor-probe.json"
    down = state != "ok"
    # Leave the last announced state intact. A fresh check after the holiday can still
    # report a continuing outage, without replaying one which has already cleared.
    if down == bool(_read(marker).get("down")) or alert_calendar.day_off(
        market_day(datetime.fromtimestamp(time.time(), UTC))
    ):
        return int(down)
    messages = {
        "market": wording.say("行情轮询逾期，请核对行情源和最新报价。"),
        "plan": wording.say("计划检查逾期，请核对计划和券商订单。"),
        "triage": wording.say("新闻初筛任务逾期，请检查积压和运行记录。"),
        "ok": wording.say("服务心跳和后台轮询已恢复。请核对中断期间的行情和券商回执。"),
    }
    body = messages.get(
        state if isinstance(state, str) else "",
        wording.say("未收到有效的服务心跳。请检查服务是否运行，并到券商核对订单。"),
    )
    title = wording.say("看板监测异常") if down else wording.say("看板监测恢复")
    print(f"QuantPixie Advisor | {title} | {body}", flush=True)
    if desktop:
        # No shell, credentials, user-supplied alert payloads or dependence on the dashboard.
        subprocess.run(["notify-send", f"QuantPixie Advisor | {title}", body], check=True, timeout=5)
    _save(marker, {"down": down})
    return int(down)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--desktop", action="store_true", help="send transitions with notify-send")
    parser.add_argument("--language", choices=wording.LANGUAGES, default="zh")
    args = parser.parse_args()
    wording.use(args.language)
    try:
        return check(args.directory, desktop=args.desktop)
    except (OSError, subprocess.SubprocessError):
        print("Advisor probe could not record or deliver a notification.")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
