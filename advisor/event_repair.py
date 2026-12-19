"""Correct the boundaries of named draft events without regenerating any trading instructions."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from . import wording
from .schemas import Plan

Key = Literal["a", "b", "c"]


class Condition(BaseModel, extra="forbid"):
    key: Key
    test: str = Field(
        min_length=1, description="这项可由约定时点和来源核对的事实判据；统一指标、门槛和等号归属"
    )


class Boundary(BaseModel, extra="forbid"):
    event_id: str
    cases: list[Condition] = Field(description="按优先级排的判据，先判哪一个由原计划的行动和退出条件决定")
    otherwise: Key = Field(description="在证据齐全且前述判据均不成立时唯一剩余的原结果")


class BoundaryEdits(BaseModel, extra="forbid"):
    events: list[Boundary] = Field(
        description="只改被点名事件的证据边界；若不能保留原有行动和结果名称，给空列表"
    )


def with_boundaries(plan: Plan, targets: set[str], edits: BoundaryEdits) -> Plan | None:
    """Atomic, by existing key, irrespective of the presentation order. Unknown is never 'otherwise'."""
    changed = plan.model_copy(deep=True)
    by_id = {event.id: event for event in changed.events}
    if not targets or len(by_id) != len(changed.events) or not targets <= by_id.keys():
        return None
    if {e.event_id for e in edits.events} != targets or len(edits.events) != len(targets):
        return None
    for edit in edits.events:
        event = by_id[edit.event_id]
        outcomes = {o.key: o for o in event.outcomes}
        order = [c.key for c in edit.cases] + [edit.otherwise]
        if (
            event.metric != "none"
            or len(outcomes) != len(event.outcomes)
            or set(outcomes) not in ({"a", "b"}, {"a", "b", "c"})
            or any(not o.label.strip() for o in event.outcomes)
            or len(order) != len(outcomes)
            or set(order) != outcomes.keys()
            or any(not c.test.strip() for c in edit.cases)
        ):
            return None
        # Cite sibling keys rather than paraphrasing a threshold and introducing a second boundary.
        for i, case in enumerate(edit.cases):
            outcomes[case.key].evidence = (
                wording.say("在约定时点与来源可核实的前提下：{test}", test=case.test.strip())
                if i == 0
                else wording.say(
                    "已核实 {prior} 不成立，且满足：{test}",
                    prior=", ".join(order[:i]),
                    test=case.test.strip(),
                )
            )
        outcomes[edit.otherwise].evidence = wording.say(
            "在约定时点，已有足够证据排除 {prior} 的全部判据时归入此项；材料不足则暂不能判定。",
            prior=", ".join(order[:-1]),
        )
    return changed
