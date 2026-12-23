"""Offline maintenance CLI. No configuration loading, Store initialization or service startup."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import sys
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import wording
from .store import check_snapshot, isolate_recovery, online_backup
from .util import iso, parse_iso, utcnow

STAMP = "%Y%m%dT%H%M%S%fZ"
NAME = re.compile(r"advisor-(\d{8}T\d{12}Z)-([a-f0-9]{64})\.sqlite3")
LATE = 36  # hours: with one snapshot a day, the last one is then half a day overdue
DRILLED = "last-drill.json"  # beside the snapshots: how the last drill went, for the service to read
OVERDUE = 8  # days: with one drill a week, the last one that passed is then a day overdue

# Why a copy was not made or could not be read back. A drill leaves the key, and the service says it in
# the reader's language, whatever the drill itself was run in.
FAULTS = {
    "private": "请用当前用户拥有的目录（0700）和普通文件（0600），不要用符号链接。",
    "device": "备份目录与源库在同一设备上，请检查加密备份盘是否已挂载。",
    "name": "请选择本工具生成的独立快照，保留原文件名。",
    "occupied": "请将副本恢复到单独的空目录，保留原库。",
    "checksum": "快照校验和不符，请检查备份盘并另选已验证的快照。",
    "missing": "找不到最新快照，请检查挂载点和每日备份日志。",
    "stale": "最新快照已过期或时间异常，请检查系统时钟和每日备份日志。",
    "platform": "此工具需要支持 Unix 权限和硬链接的文件系统。",
    "files": "请检查路径、权限、可用空间、硬链接支持和锁等待。",
    "database": "无法读取或验证数据库，请检查源库、锁和备份完整性。",
}


class BackupError(ValueError):
    """An operator-facing diagnostic that contains no database contents, by its key in ``FAULTS``."""

    def __init__(self, fault: str) -> None:
        super().__init__(wording.say(FAULTS[fault]))
        self.fault = fault


def _private(path: Path, directory: bool = False) -> None:
    info = path.lstat()
    expected = stat.S_IFDIR | 0o700 if directory else stat.S_IFREG | 0o600
    if info.st_uid != os.getuid() or info.st_mode != expected:
        raise BackupError("private")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _publish(path: Path, destination: Path) -> None:
    # Same filesystem, no replacement even if another process wins the race.
    with path.open("rb") as stream:
        os.fsync(stream.fileno())
    os.link(path, destination)
    fd = os.open(destination.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create(source: Path, directory: Path, allow_same_device: bool = False) -> dict:
    _private(source.parent, directory=True)
    _private(source)
    for suffix in ("-wal", "-shm", "-journal"):
        with suppress(FileNotFoundError):
            _private(Path(f"{source}{suffix}"))
    _private(directory, directory=True)
    if not allow_same_device and source.stat().st_dev == directory.stat().st_dev:
        raise BackupError("device")
    stamp = datetime.now(UTC).strftime(STAMP)
    with TemporaryDirectory(dir=directory) as scratch:
        copy = Path(scratch) / "copy"
        online_backup(source, copy)
        _private(copy)
        report = check_snapshot(copy)
        destination = directory / f"advisor-{stamp}-{_digest(copy)}.sqlite3"
        _publish(copy, destination)
        return {"snapshot": destination.name, **report}


def restore(snapshot: Path, directory: Path, *, drill: bool = False) -> dict:
    _private(snapshot.parent, directory=True)
    _private(snapshot)
    _private(directory, directory=True)
    match = NAME.fullmatch(snapshot.name)
    if not match or any(Path(f"{snapshot}{s}").exists() for s in ("-wal", "-shm", "-journal")):
        raise BackupError("name")
    if not drill and any(directory.iterdir()):
        raise BackupError("occupied")
    with TemporaryDirectory(dir=directory) as scratch:
        copy = Path(scratch) / "copy"
        copy.touch(mode=0o600, exist_ok=False)
        shutil.copyfile(snapshot, copy)
        _private(copy)
        if _digest(copy) != match[2]:
            raise BackupError("checksum")
        report = check_snapshot(copy)
        isolate_recovery(copy)
        if check_snapshot(copy) != report:
            raise sqlite3.DatabaseError
        if not drill:
            _publish(copy, directory / "recovered.sqlite3")
        return {"snapshot": snapshot.name, **report}


def newest(directory: Path) -> tuple[Path, datetime] | None:
    """The latest snapshot published there and when it was begun, by its name alone. A file with
    another name, or a time that is none, is no snapshot."""
    for snapshot in sorted(directory.glob("advisor-*.sqlite3"), reverse=True):
        if match := NAME.fullmatch(snapshot.name):
            with suppress(ValueError):
                return snapshot, datetime.strptime(match[1], STAMP).replace(tzinfo=UTC)
    return None


def current(begun: datetime, max_age_hours: int = LATE) -> bool:
    """False also for a snapshot from the future: one of the two clocks was wrong."""
    return 0 <= (datetime.now(UTC) - begun).total_seconds() <= max_age_hours * 3600


def rehearse(directory: Path, max_age_hours: int) -> dict:
    _private(directory, directory=True)
    if (last := newest(directory)) is None:
        raise BackupError("missing")
    snapshot, begun = last
    if not current(begun, max_age_hours):
        raise BackupError("stale")
    return restore(snapshot, directory, drill=True)


def _moment(text: str) -> datetime:
    """A time on file, as long as it can be put on file again."""
    return parse_iso(iso(parse_iso(text)))


def last_drill(directory: Path) -> dict | None:
    """How the last drill went: when it was (``at``), what ended it (``fault``, None where it passed) and
    when one last passed (``passed_at``). None where no drill has left word."""
    kept = directory / DRILLED
    try:
        if not stat.S_ISREG(kept.lstat().st_mode):
            return None  # a pipe would keep whoever reads it waiting
        word = json.loads(kept.read_text(encoding="utf-8"))
        fault, passed = word["fault"], word["passed_at"]
        return {
            "at": _moment(word["at"]),
            "fault": None if fault is None else str(fault),
            "passed_at": _moment(passed) if passed else None,
        }
    except (OSError, ValueError, OverflowError, TypeError, KeyError, AttributeError):
        return None  # none was kept, or what is there was not left by a drill


def _leave_word(directory: Path, fault: str | None) -> None:
    """Keep how a drill went, replacing the word of the one before. Where it cannot be kept, the drill
    stands as it went, and the service finds none that passed for too long."""
    now, before = utcnow(), last_drill(directory) or {"passed_at": None}
    passed = before["passed_at"] if fault else now
    word = {"at": iso(now), "fault": fault, "passed_at": iso(passed) if passed else None}
    with suppress(OSError), TemporaryDirectory(dir=directory) as scratch:
        draft = Path(scratch) / DRILLED
        draft.touch(mode=0o600, exist_ok=False)
        with draft.open("w", encoding="utf-8") as stream:
            stream.write(json.dumps(word))
            stream.flush()
            os.fsync(stream.fileno())
        draft.replace(directory / DRILLED)


def main() -> int:
    language = argparse.ArgumentParser(add_help=False)
    language.add_argument("--language", choices=("zh", "en"), default="zh")
    wording.use(language.parse_known_args()[0].language)
    parser = argparse.ArgumentParser(
        parents=[language], description=wording.say("仅处理数据库副本，不启动服务。")
    )
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("create", help=wording.say("在线备份到已挂载的加密盘。"))
    backup.add_argument("source", type=Path)
    backup.add_argument("directory", type=Path)
    backup.add_argument("--allow-same-device", action="store_true", help=wording.say("仅供同盘测试。"))
    drill = commands.add_parser("drill", help=wording.say("临时恢复最新快照并核验，结束后移除临时副本。"))
    drill.add_argument("directory", type=Path)
    drill.add_argument("--max-age-hours", type=int, default=LATE)
    recover = commands.add_parser("restore", help=wording.say("在空目录中生成已核验的 recovered.sqlite3。"))
    recover.add_argument("snapshot", type=Path)
    recover.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        if os.name != "posix":
            raise BackupError("platform")
        if args.command == "create":
            report = create(args.source, args.directory, args.allow_same_device)
        elif args.command == "drill":
            report = rehearse(args.directory, args.max_age_hours)
        else:
            report = restore(args.snapshot, args.directory)
    except (OSError, sqlite3.Error, ValueError, OverflowError) as error:
        if isinstance(error, BackupError):
            fault = error.fault
        else:
            fault = "files" if isinstance(error, OSError) else "database"
        if args.command == "drill":
            _leave_word(args.directory, fault)
        print(f"{type(error).__name__}: {wording.say(FAULTS[fault])}", file=sys.stderr)
        return 1
    if args.command == "drill":
        _leave_word(args.directory, None)
    print(json.dumps({"command": args.command, **report}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
