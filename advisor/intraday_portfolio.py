"""Bounded, read-only handoff from an independent signal producer. Never load producer code."""

from __future__ import annotations

import hashlib
import os
import re
import stat
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .util import MARKET_TZ

_DIRECTORY = "intraday-portfolio"
MAX_REPLAY = 32 << 20
# An indicative first-quote study has no decision/arrival pair and cannot be traded.
MARK_POLICY = hashlib.sha256(b"intraday-mark-1").hexdigest()
DEFAULT = "primary"  # Keep existing single-feed installations and bookmarks working.
WATCH = "watch"
MAX_PORTFOLIOS = 32
KEY = r"[a-z][a-z0-9_-]{0,39}"
_Hash = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{1,20}$")]
_Count = Annotated[int, Field(ge=0, le=10**8)]
_Amount = Annotated[float, Field(ge=0, le=10**8)]


_STRICT = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


class Text(BaseModel):
    model_config = _STRICT

    zh: str = Field(min_length=1, max_length=600)
    en: str = Field(min_length=1, max_length=1000)


class Group(BaseModel):
    model_config = _STRICT

    code: _Code
    label: Text
    description: Text
    limit: float = Field(gt=0, le=10**8)
    shares: int | None = Field(default=None, ge=1, le=10**6)


class Profile(BaseModel):
    model_config = _STRICT

    format: Literal["portfolio-1"]
    name: Text
    description: Text
    limitations: Text
    groups: list[Group] = Field(min_length=1, max_length=16)
    capital: int = Field(ge=1, le=10**8)
    start: date
    through: date
    days: int = Field(ge=1, le=5000)
    signals: int = Field(ge=0, le=50000)
    history: _Hash
    policy: _Hash

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if (
            self.start > self.through
            or len({x.code for x in self.groups}) != len(self.groups)
            or any(x.limit > self.capital for x in self.groups)
        ):
            raise ValueError("profile")
        return self


class Observation(BaseModel):
    model_config = _STRICT

    symbol: str = Field(pattern=r"^[A-Z][A-Z0-9.-]{0,15}$")
    group: _Code
    at: datetime
    state: Literal["seen", "planned", "holding", "closing", "closed", "skip", "unknown"]
    reserved: _Amount
    shares: _Count
    clips: _Count
    pnl: float | None = None
    note: Text | None = None


class Pulse(BaseModel):
    model_config = _STRICT

    policy: _Hash
    history: _Hash
    written: datetime
    session: date
    status: Literal["waiting", "preparing", "watching", "closed", "partial", "unavailable"]
    universe: _Count
    seen: _Count
    reserved: _Amount
    peak: _Amount
    message: Text
    observations: list[Observation] = Field(max_length=512)

    def verify(self, profile: Profile) -> None:
        limits = {g.code: g for g in profile.groups}
        if (
            self.history != profile.history
            or self.policy != profile.policy
            or self.written.tzinfo is None
            or not self.reserved <= self.peak <= profile.capital
            or abs(sum(r.reserved for r in self.observations) - self.reserved) > 0.005
        ):
            raise ValueError("pulse")
        for r in self.observations:
            group = limits.get(r.group)
            if (
                not group
                or r.at.tzinfo is None
                or r.at > self.written
                or r.at.astimezone(MARKET_TZ).date() != self.session
                or r.reserved > group.limit + 0.000001
                or (group.shares is not None and r.shares > group.shares)
                or (r.pnl is not None and r.state != "closed")
                or (r.state in ("closed", "skip") and (r.reserved or r.shares))
                or (r.state in ("holding", "closing") and not (r.reserved and r.shares))
            ):
                raise ValueError("observation")


def directory_for(root: Path, key: str) -> Path:
    if key == DEFAULT:
        return root / _DIRECTORY
    if not re.fullmatch(KEY, key) or key == WATCH:
        raise ValueError("portfolio id")
    return root / _DIRECTORY / "strategies" / key


class Replaced(ValueError):
    """The named file changed identity while it was being opened or read."""


def _read(root: Path, filename: str, limit: int, key: str = DEFAULT) -> bytes:
    """Only fixed files. Reject links, devices, oversized input and in-place changes."""
    directory = directory_for(root, key)
    file = directory / filename
    if directory.is_symlink() or directory.resolve() != directory.absolute():
        raise ValueError("directory")
    before = file.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink > 1 or not 0 < before.st_size <= limit:
        raise ValueError("file")
    # Even lstat can finish on the displaced inode of an atomic rename.
    if before.st_nlink == 0:
        raise Replaced("replaced")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(file, flags | getattr(os, "O_BINARY", 0)), "rb") as handle:
        actual = os.fstat(handle.fileno())
        if not stat.S_ISREG(actual.st_mode) or actual.st_nlink > 1:
            raise ValueError("file")
        if not os.path.samestat(actual, before) or actual.st_nlink == 0:
            raise Replaced("replaced")
        data = handle.read(before.st_size + 1)
        after = os.fstat(handle.fileno())
    if (
        len(data) != before.st_size
        or after.st_size != before.st_size
        or after.st_mtime_ns != before.st_mtime_ns
        or after.st_nlink > 1
    ):
        raise ValueError("changed")
    if after.st_nlink == 0:
        raise Replaced("replaced")
    return data


def installed(root: Path) -> list[str]:
    directory = root / _DIRECTORY
    found = []
    try:
        if directory.is_symlink() or directory.resolve() != directory.absolute():
            return []
        if (directory / "profile.json").is_file():
            found.append(DEFAULT)
        bank = directory / "strategies"
        if bank.is_dir() and not bank.is_symlink():
            for folder in bank.iterdir():
                if (
                    folder.name not in (DEFAULT, WATCH)
                    and re.fullmatch(KEY, folder.name)
                    and not folder.is_symlink()
                    and (folder / "profile.json").is_file()
                ):
                    found.append(folder.name)
                    if len(found) > MAX_PORTFOLIOS:
                        raise ValueError("portfolio count")
    except OSError:
        pass
    return sorted(found, key=lambda item: (item != DEFAULT, item))


def available(root: Path) -> bool:
    try:
        return bool(installed(root))
    except (OSError, ValueError):
        return False


def profile_for(root: Path, key: str) -> Profile:
    return Profile.model_validate_json(_read(root, "profile.json", 64 << 10, key))


def status(root: Path, key: str = DEFAULT) -> dict:
    profile = profile_for(root, key)
    now = datetime.now(UTC)
    try:
        pulse = Pulse.model_validate_json(_read(root, "pulse.json", 1 << 20, key))
        pulse.verify(profile)
        age = (now - pulse.written).total_seconds()
        if age < -1:
            raise ValueError("clock")
        result, stale = pulse.model_dump(mode="json"), age > 45
    except (OSError, ValueError, OverflowError):
        result, stale = None, True
    return {
        "key": key,
        "profile": profile.model_dump(mode="json"),
        "pulse": result,
        "stale": stale,
        "server_time": now.isoformat(),
    }


def history(root: Path, revision: str, key: str = DEFAULT) -> bytes:
    profile = profile_for(root, key)
    if revision != profile.history:
        raise ValueError("revision")
    data = _read(root, "history.json", MAX_REPLAY, key)
    if hashlib.sha256(data).hexdigest() != revision:
        raise ValueError("digest")
    return data
