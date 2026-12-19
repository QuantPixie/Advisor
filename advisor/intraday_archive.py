"""Read-only proposals against a registered history. No observations, code or trading authority."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from . import intraday_portfolio as panel
from . import wording
from .analytics.intraday import VERSION

# Only a question explicitly asking for the on-host catalogue can supply this material.
# Neither an ordinary assistant tool call nor a file from Local replay can select a source.
STARTERS = ("【日内回测】【历史策略】", "[Intraday backtest][Historical strategies]")


class Scenario(BaseModel):
    """Only inputs already accepted by local-replay.js. Missing values inherit the snapshot."""

    model_config = ConfigDict(extra="forbid", strict=True)
    capital: int | None = Field(None, ge=1, le=10**8)
    model: bool | None = None
    extra: int | None = Field(None, ge=0, le=100)
    delay: int | None = Field(None, ge=1, le=30)
    depth: int | None = Field(None, ge=1, le=100)
    participation: int | None = Field(None, ge=1, le=100)
    locked: bool | None = None
    single: bool | None = None
    reserveAge: bool | None = None
    pause: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{0,20}$")


class Selection(Scenario):
    history: str
    groups: list[str] = Field(min_length=1, max_length=16)
    start: date | None = None
    end: date | None = None
    separate: bool = False
    benchmark: str | None = Field(None, min_length=1, max_length=64)
    priority_run: str | None = Field(None, min_length=1, max_length=64)
    compare: list[Scenario] = Field(default_factory=list, max_length=8)


def fixed_report(run: dict) -> bool:
    """Only a single fixed opportunity per day can be suppressed without hiding a later one."""
    spec, ctx = run["spec"], run["context"]
    strategy = spec["strategy"]
    signals = strategy.get("signals", [])
    return (
        run["state"] == "complete"
        and spec.get("execution") == "quotes"
        and "parallel" not in spec
        and strategy.get("max_shares") == 1
        and not strategy.get("news_minutes")
        and not strategy.get("steps")
        and len(signals) == 1
        and not signals[0].get("until")
        and ctx.get("source") == "alpaca"
        and ctx.get("policy", {}).get("version") == VERSION
        and ctx.get("fill_policy") == "sized-exit-1"
        and ctx.get("processed") == ctx.get("total")
        and bool(ctx.get("total") and ctx.get("digest"))
    )


@dataclass(frozen=True)
class Archive:
    key: str
    profile: panel.Profile

    @property
    def ref(self) -> str:
        # Opaque, stable across turns, invalidated by changing any part of the profile.
        material = self.key + "/" + self.profile.model_dump_json()
        return "H" + hashlib.sha256(material.encode()).hexdigest()[:16]

    def labels(self) -> dict[str, str]:
        return {g.code: getattr(g.label, wording.language())[:80] for g in self.profile.groups}

    def brief(self) -> dict:
        p = self.profile
        return {
            "history": self.ref,
            **({"basis": "mark"} if p.policy == panel.MARK_POLICY else {}),
            "name": getattr(p.name, wording.language())[:100],
            "groups": self.labels(),
            "start": p.start.isoformat(),
            "end": p.through.isoformat(),
            "capital": p.capital,
        }

    def _target(self) -> dict:
        p = self.profile
        target: dict = {"key": self.key, "revision": p.history, "policy": p.policy}
        # Unlike replay budgets, indicative share counts are derived from the
        # profile, not stored in the history. Pin both inputs to the proposal.
        if p.policy == panel.MARK_POLICY:
            (group,) = p.groups
            if not group.shares:
                raise ValueError("mark terms")
            target["terms"] = {
                "group": group.code,
                "start": str(p.start),
                "through": str(p.through),
                "capital": p.capital,
                "limit": group.limit,
                "shares": group.shares,
            }
        return target

    def bind(self, plan: Selection, report: dict | None = None, benchmark: Archive | None = None) -> dict:
        p = self.profile
        groups = set(plan.groups)
        if (
            plan.history != self.ref
            or len(groups) != len(plan.groups)
            or groups - self.labels().keys()
            or any(s.pause and s.pause not in groups for s in [plan, *plan.compare])
            or any(not s.model_dump(exclude_none=True) for s in plan.compare)
            or not p.start <= (plan.start or p.start) <= (plan.end or p.through) <= p.through
        ):
            raise ValueError("history")
        options = plan.model_dump(mode="json", exclude_none=True)
        result = {
            **self._target(),
            "options": {"start": str(p.start), "end": str(p.through), "capital": p.capital, **options},
        }
        scoped = result["options"]
        original = (
            scoped["capital"] == p.capital
            and scoped["start"] == str(p.start)
            and scoped["end"] == str(p.through)
            and not plan.compare
            and set(scoped)
            <= {
                "history",
                "groups",
                "start",
                "end",
                "capital",
                "separate",
                "compare",
                "priority_run",
                "benchmark",
            }
        )
        if plan.benchmark or p.policy == panel.MARK_POLICY:
            marker = benchmark if plan.benchmark else self
            if (
                not original
                or plan.priority_run
                or not marker
                or (plan.benchmark and (marker.ref != plan.benchmark or p.policy == panel.MARK_POLICY))
                or marker.profile.policy != panel.MARK_POLICY
                or len(marker.profile.groups) != 1
                or (marker.profile.start, marker.profile.through, marker.profile.capital)
                != (p.start, p.through, p.capital)
            ):
                raise ValueError("benchmark")
            if plan.benchmark:
                scoped.pop("benchmark")
                result["benchmark"] = {"history": marker.ref, **marker._target()}
        if plan.priority_run:
            # The optional, separately labelled audit reorders fixed opportunities.
            # No custom sizing or execution changes can be inferred from a stored report.
            scoped.pop("priority_run")
            if (
                not report
                or report["id"] != plan.priority_run
                or not fixed_report(report)
                or report["spec"]["start"] != scoped["start"]
                or report["spec"]["end"] != scoped["end"]
                or not original
            ):
                raise ValueError("priority")
            result["priority"] = {"id": report["id"], "digest": report["context"]["digest"]}
        return result


def recipe(bound: dict) -> dict:
    """Keep conversational follow-ups free of paths, programme keys and digests."""
    options = bound["options"].copy()
    if priority := bound.get("priority"):
        options["priority_run"] = priority["id"]
    if benchmark := bound.get("benchmark"):
        options["benchmark"] = benchmark["history"]
    return options


def catalogue(root: Path) -> dict[str, Archive]:
    """Bounded profile metadata only. Never read a pulse, a ledger or the history here."""
    result = {}
    for key in panel.installed(root):
        try:
            item = Archive(key, panel.profile_for(root, key))
        except (OSError, ValueError, OverflowError):
            continue
        result[item.ref] = item
    return result
