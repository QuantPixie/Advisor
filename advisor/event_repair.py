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
        min_length=1,
        description=(
            "The factual test for this outcome, which can be checked at the agreed time and against the "
            "agreed source. Use the same measure and the same threshold throughout, and say which side of "
            "it equality falls on"
        ),
    )


class Boundary(BaseModel, extra="forbid"):
    event_id: str
    cases: list[Condition] = Field(
        description=(
            "The tests in order of priority; which one is judged first is decided by the actions and exit "
            "conditions of the original plan"
        )
    )
    otherwise: Key = Field(
        description=(
            "The one original outcome that remains when the evidence is complete and none of the tests "
            "above holds"
        )
    )


class BoundaryEdits(BaseModel, extra="forbid"):
    events: list[Boundary] = Field(
        description=(
            "Change only the evidence boundaries of the events that were named. An empty list when the "
            "original actions and outcome names cannot be kept"
        )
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
