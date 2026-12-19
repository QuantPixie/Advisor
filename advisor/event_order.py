"""The order an event's outcomes are judged in, set by rule from what each one does.

An event the model judges is answered by going down its outcomes in the order listed: the first
whose evidence is established is the answer, and if one before it can be neither established nor
ruled out the answer is unclear (``ordered_answer``). Two outcomes whose words could both fit the
same report are therefore never a contradiction: the earlier one is the answer, and a report none
of them fits is unclear, which sends nothing and asks the reader. What has to be right is the order
itself, and that is not left to the model: an outcome that sells comes first, then one that only
protects (takes back buys, sets a stop or a target), then one that changes nothing, and one that
buys comes last. A report that fits a buying outcome and a selling one is read as the selling one,
and an outcome that would buy is answered only once every outcome before it has been ruled out.

An event an indicator answers is left as written: its first outcome is the one the reading true
brings (``planner._judge``).
"""

from __future__ import annotations

from typing import Any

# How much an outcome adds to the risk carried, by what its steps do. Lower is judged first.
SELLS, PROTECTS, NOTHING, BUYS = range(4)
UNCLEAR = "unclear"


def _get(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name)


def rank(ref: str, entries: list[Any], exits: list[Any]) -> int:
    """What the outcome ``ref`` (``e1.a``) does, as one of the ranks above."""
    exits = [e for e in exits if _get(e, "kind") not in ("review_up", "review_down")]

    def brings(step: Any) -> bool:
        return ref in (_get(step, "after") or []) and ref not in (_get(step, "until") or [])

    if any(_get(e, "kind") == "sell" and brings(e) for e in exits):
        return SELLS
    if any(brings(e) for e in entries):
        return BUYS
    if any(ref in (_get(e, "until") or []) for e in entries) or any(brings(e) for e in exits):
        return PROTECTS
    return NOTHING


def judged_by_model(event: Any) -> bool:
    return _get(event, "metric") in (None, "none")


def protective_first(events: list[Any], entries: list[Any], exits: list[Any]) -> list[str]:
    """Put the outcomes of each model-judged event in the order they are judged in, in place.

    Returns the ids of the events whose order changed. The keys stay what they were, so the steps
    that name them still do; only the order they are looked at in moves.
    """
    moved = []
    for event in events:
        if not judged_by_model(event):
            continue
        outcomes, eid = _get(event, "outcomes"), _get(event, "id")
        ordered = sorted(outcomes, key=lambda o: rank(f"{eid}.{_get(o, 'key')}", entries, exits))
        if [_get(o, "key") for o in ordered] != [_get(o, "key") for o in outcomes]:
            outcomes[:] = ordered
            moved.append(eid)
    return moved


def ordered_answer(keys: list[str], checks: list[Any]) -> str:
    """The outcome a checkpoint settles on, from what was found of each outcome, by rule.

    ``keys`` are the event's outcomes in the order listed; ``checks`` say of each whether its
    evidence is established (``yes``), ruled out (``no``) or neither (``unknown``). Going down the
    list, the first established is the answer; one before it that is not ruled out, or none
    established at all, and the answer is unclear. Whatever the model wrote as its answer does not
    enter into it.
    """
    found = {}
    for check in checks:
        found.setdefault(_get(check, "key"), _get(check, "holds"))
    for key in keys:
        holds = found.get(key)
        if holds == "yes":
            return key
        if holds != "no":
            return UNCLEAR
    return UNCLEAR
