"""The order an event's outcomes are judged in, and the answer a checkpoint settles on, are the rules'."""

from __future__ import annotations

from advisor.event_order import ordered_answer, protective_first


def event(*keys: str, metric: str = "none") -> dict:
    return {"id": "e1", "metric": metric, "outcomes": [{"key": key} for key in keys]}


def test_an_outcome_that_sells_or_protects_is_judged_before_one_that_buys():
    entries = [
        {"price": 80.0, "after": ["e1.a"], "until": []},  # a buys
        {"price": 70.0, "after": [], "until": ["e1.b"]},  # b takes a buy back
    ]
    exits = [{"kind": "sell", "after": ["e1.c"], "until": []}]  # c sells at once
    plan = [event("a", "b", "c", "d")]  # d does nothing
    assert protective_first(plan, entries, exits) == ["e1"]
    assert [o["key"] for o in plan[0]["outcomes"]] == ["c", "b", "d", "a"]
    # Already in order: nothing moves.
    assert protective_first(plan, entries, exits) == []


def test_an_event_an_indicator_answers_keeps_its_first_outcome_first():
    entries = [{"price": 80.0, "after": ["e1.a"], "until": []}]
    exits = [{"kind": "sell", "after": ["e1.b"], "until": []}]
    plan = [event("a", "b", metric="price")]
    assert protective_first(plan, entries, exits) == []
    assert [o["key"] for o in plan[0]["outcomes"]] == ["a", "b"]


def test_the_first_established_outcome_counts_and_an_unread_one_before_it_settles_nothing():
    keys = ["c", "b", "a"]

    def found(**holds: str) -> list[dict]:
        return [{"key": key, "holds": value} for key, value in holds.items()]

    assert ordered_answer(keys, found(c="no", b="yes")) == "b"
    # A report that fits two outcomes is the earlier one's.
    assert ordered_answer(keys, found(c="yes", b="yes", a="yes")) == "c"
    # One before it neither established nor ruled out: unclear, whatever comes after.
    assert ordered_answer(keys, found(c="unknown", b="yes")) == "unclear"
    assert ordered_answer(keys, found(b="yes")) == "unclear"  # c never looked at
    # None established: unclear, never a fallback.
    assert ordered_answer(keys, found(c="no", b="no", a="no")) == "unclear"
    assert ordered_answer(keys, []) == "unclear"
