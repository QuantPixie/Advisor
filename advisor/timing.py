"""Local wall-clock observations for a single attempt at a queued analysis."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from . import __version__
from .util import utcnow

if TYPE_CHECKING:
    from .store import Store

log = logging.getLogger(__name__)


def timestamp() -> str:
    return utcnow().isoformat(timespec="milliseconds").replace("+00:00", "Z")


@cache
def version() -> str:
    root = Path(__file__).resolve().parent.parent
    if (root / ".git").exists():
        try:
            revision = subprocess.check_output(
                ["git", "rev-parse", "--verify", "HEAD"],
                cwd=root,
                text=True,
                stderr=subprocess.DEVNULL,
                timeout=1,
            ).strip()
            return f"{__version__}+{revision}"
        except (OSError, subprocess.SubprocessError):
            pass
    return __version__


def record(write: Callable[..., Any], *args: Any) -> None:
    """Timing writes must never make the scheduler drop or repeat the underlying work."""
    try:
        write(*args)
    except Exception as error:
        # Keep customer data and database values out of timing diagnostics.
        log.warning(
            "Could not write analysis timing (%s): %s",
            getattr(write, "__name__", "storage"),
            type(error).__name__,
        )


def failed_state(error: BaseException) -> str:
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    cause: BaseException | None = error
    seen: set[int] = set()
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, TimeoutError):
            return "timeout"
        seen.add(id(cause))
        cause = cause.__cause__
    return "failed"


@dataclass
class Attempt:
    id: str = field(default_factory=lambda: uuid4().hex)
    started: float = field(default_factory=time.monotonic)
    stages: list[dict[str, Any]] = field(default_factory=list)
    state: str = "succeeded"
    advisory_id: int | None = None
    alert_at: str | None = None
    requeued: bool = False
    closed: bool = False
    job_id: str | None = None

    def finish(self) -> tuple[float, float]:
        self.closed = True
        elapsed = time.monotonic() - self.started
        # A page reader can outlive the local call that asked for it. Its remote outcome is unknown.
        for span in self.stages:
            if span["state"] == "running":
                span.update(state="interrupted", seconds=round(elapsed - span["start_seconds"], 6))
        return round(elapsed, 6), self.model_seconds()

    def model_seconds(self) -> float:
        """Union of the primary model wait and observed calls (the news gate may be the only one).
        Parallel writers, research and page reads inside another measured wait count once."""
        intervals = sorted(
            (s["start_seconds"], s["start_seconds"] + s["seconds"])
            for s in self.stages
            if s["name"] in ("model", "model_call") and "seconds" in s
        )
        total = covered_until = 0.0
        for start, end in intervals:
            total += max(0.0, end - max(covered_until, start))
            covered_until = max(covered_until, end)
        return round(total, 6)


_attempt: ContextVar[Attempt | None] = ContextVar("analysis_attempt", default=None)
_parent: ContextVar[str | None] = ContextVar("analysis_stage", default=None)


def call_ids() -> dict[str, str]:
    """Capture at call start, since an in-flight page read can finish after the attempt closes."""
    if (attempt := current_attempt()) and attempt.job_id:
        return {"job_id": attempt.job_id, "attempt_id": attempt.id}
    return {}


def current_attempt() -> Attempt | None:
    attempt = _attempt.get()
    return attempt if attempt and not attempt.closed else None


@contextmanager
def using_attempt(attempt: Attempt | None, parent_id: str | None = None) -> Iterator[None]:
    token = _attempt.set(attempt)
    parent = _parent.set(parent_id)
    try:
        yield
    finally:
        _parent.reset(parent)
        _attempt.reset(token)


def current_stage_id() -> str | None:
    return _parent.get()


@contextmanager
def stage(name: str, **metadata: Any) -> Iterator[dict[str, Any]]:
    attempt = current_attempt()
    if attempt is None:
        yield metadata
        return
    started = time.monotonic()
    stage_id = f"{attempt.id}/{len(attempt.stages) + 1}"
    span = {
        "id": stage_id,
        "name": name,
        "parent_id": _parent.get(),
        "start_seconds": round(started - attempt.started, 6),
        "state": "running",
    }
    attempt.stages.append(span)
    token = _parent.set(stage_id)
    try:
        yield metadata
    except BaseException as error:
        span["state"] = failed_state(error)
        raise
    else:
        span["state"] = "succeeded"
    finally:
        _parent.reset(token)
        if not attempt.closed:
            span.update(metadata, seconds=round(time.monotonic() - started, 6))


def saved(store: Store, advisory_id: int) -> None:
    if (attempt := current_attempt()) and attempt.advisory_id is None:
        attempt.advisory_id = advisory_id
        # The report is visible before notifications finish. Preserve the association and
        # completed stages even if the process stops while a delivery is outstanding.
        record(store.saved_attempt_timing, attempt.id, advisory_id, attempt.stages, attempt.model_seconds())


def alert_visible(store: Store, advisory_id: int | None) -> None:
    if (attempt := current_attempt()) and advisory_id is not None and attempt.advisory_id == advisory_id:
        if attempt.alert_at is None:
            attempt.alert_at = timestamp()
            record(store.alert_timing, attempt.id, attempt.alert_at)


@contextmanager
def measure(store: Store, job: dict[str, Any]) -> Iterator[Attempt]:
    """One dispatch, including admission and notification. Backoff belongs to the next attempt."""
    attempt = Attempt()
    job_id = job.get("job_id")
    if job_id is None:  # a caller exercising admission directly, outside the instrumented queue
        yield attempt
        return
    attempt.job_id = job_id
    number = job["attempt_number"] = job.get("attempt_number", 0) + 1
    record(
        store.start_attempt_timing,
        job_id,
        attempt.id,
        number,
        timestamp(),
        round(max(attempt.started - job["queued_clock"], 0), 6),
    )
    try:
        with using_attempt(attempt):
            yield attempt
    except BaseException as error:
        attempt.state = failed_state(error)
        raise
    finally:
        elapsed, model = attempt.finish()
        job_state = "retry" if attempt.requeued else "failed" if attempt.state == "timeout" else attempt.state
        record(
            store.finish_attempt_timing,
            job_id,
            attempt.id,
            attempt.state,
            job_state,
            elapsed,
            model,
            attempt.stages,
            attempt.advisory_id,
            attempt.alert_at,
        )
