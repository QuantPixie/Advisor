"""The plan writer may only fill missing exit bases and must still validate the whole plan."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest
from conftest import analysis
from pydantic import ValidationError

from advisor import evidence
from advisor import llm as llm_module
from advisor.jev import Asked
from advisor.llm import LLM, LLMError, Reply
from advisor.prompts import SYSTEM
from advisor.schemas import Plan
from advisor.settings import DEFAULTS


def plan():
    draft = analysis().plan.model_dump()
    draft["change"] = "沿用上一版止盈，但 ACCOUNT-PRIVATE 改为收盘确认。"
    draft["exits"] = [
        dict(kind="target", price=p, sell_pct=33, why="PRIVATE", after=[], until=[]) for p in (110, 120)
    ]
    return draft


def valid():
    p = plan()
    for i, row in enumerate(p["exits"]):
        row["basis"] = ("touch", "close")[i]
    return p


async def play(
    tmp_path, replies, *, judge=None, enabled=True, system="system", user="material", task="analysis"
):
    runner = LLM(DEFAULTS["llm"], tmp_path)
    runner.repair_plan_basis = enabled
    runner.jev = judge
    sent = []

    async def complete(system, prompt, schema, task, research, tools, counsel, **kw):
        sent.append((schema, kw, task, research, tools, counsel, prompt))
        value = replies[len(sent) - 1]
        if isinstance(value, Exception):
            raise value
        return Reply(value if isinstance(value, str) else json.dumps(value), tokens=30), "same:model · high"

    runner._complete = complete
    try:
        result, receipt = await runner._written(Plan, system, user, task, False, None, False)
        if judge:
            await asyncio.sleep(0)
        return result.model_dump(), receipt, sent
    finally:
        await runner.close()


async def test_repair_is_atomic_uses_same_writer_and_preserves_original(tmp_path):
    draft = plan()
    original = json.dumps(draft)
    result, receipt, sent = await play(tmp_path, [draft, {"exit_0_basis": "touch", "exit_1_basis": "close"}])
    assert result == valid() and json.dumps(draft) == original and receipt.tokens == 60
    assert list(sent[1][0]["properties"]) == ["exit_0_basis", "exit_1_basis"]
    assert sent[0][1]["planning"] is True
    assert sent[1][1:6] == (
        {"planning": True, "required_model": "same:model · high"},
        "analysis",
        False,
        None,
        False,
    )
    assert "unknown" in sent[1][0]["properties"]["exit_0_basis"]["enum"]


async def test_equal_prices_keep_the_basis_of_each_distinct_step(tmp_path):
    frozen = valid()
    first, second = frozen["exits"]
    second.update(price=first["price"], until=["e1.a"])
    frozen["exits"].append(first | {"sell_pct": 25, "basis": "close", "after": ["e1.b"]})
    draft = json.loads(json.dumps(frozen))
    del draft["exits"][0]["basis"]
    del draft["exits"][2]["basis"]
    result, _, sent = await play(tmp_path, [draft, {"exit_0_basis": "touch", "exit_2_basis": "close"}])
    assert len(sent) == 2 and result == frozen


async def test_conflicting_keys_in_text_encoded_exits_require_whole_retry(tmp_path):
    draft = plan()
    rows = json.dumps(draft["exits"])
    draft["exits"] = rows.replace('"kind": "target"', '"kind": "stop", "kind": "target"', 1)
    result, _, sent = await play(tmp_path, [draft, valid()])
    assert result == valid() and len(sent) == 2
    assert sent[0][0] == sent[1][0]


@pytest.mark.parametrize(
    "bad",
    [
        {"exit_0_basis": "touch", "exit_1_basis": "unknown"},
        {"exit_0_basis": "touch"},
        {"exit_0_basis": "close", "exit_1_basis": "close", "exits": []},
        '{"exit_0_basis":"touch","exit_1_basis":"touch","exit_1_basis":"close"}',
        {"exit_0_basis": ["close"], "exit_1_basis": "close"},
        LLMError("unavailable"),
    ],
)
async def test_invalid_or_abstaining_patch_uses_last_whole_attempt(tmp_path, bad):
    result, _, sent = await play(tmp_path, [plan(), bad, valid()])
    assert result == valid()
    assert [set(row[0]["properties"]) == set(valid()) for row in sent] == [True, False, True]
    with pytest.raises(LLMError, match="结构"):
        await play(tmp_path, [plan(), bad, plan()])


@pytest.mark.parametrize(
    "variant",
    ["valid", "recoverable", "mixed", "non_leaf", "malformed", "wrong_value", "disabled", "other_task"],
)
async def test_other_outputs_keep_the_original_path(tmp_path, variant):
    draft = valid() if variant in ("valid", "recoverable") else plan()
    if variant == "recoverable":
        draft["exits"][0]["kind"] = "stop"
        del draft["exits"][0]["sell_pct"]
    elif variant == "mixed":
        del draft["summary"]
    elif variant == "non_leaf":
        draft["exits"] = "invalid"
    elif variant == "malformed":
        draft = "bad JSON"
    elif variant == "wrong_value":
        draft["exits"][0]["basis"] = "market"
    j = Mock()
    j.mode.return_value = "shadow"
    _, _, sent = await play(
        tmp_path,
        [draft, valid()],
        judge=j,
        enabled=variant != "disabled",
        task="triage" if variant == "other_task" else "analysis",
    )
    assert len(sent) == (1 if variant in ("valid", "recoverable") else 2)
    assert all(row[0]["properties"].keys() == valid().keys() for row in sent)
    j.ask.assert_not_called()


async def test_merged_plan_must_pass_full_validator(tmp_path, monkeypatch):
    read = llm_module._read

    def check(shape, schema, raw):
        result = read(shape, schema, raw)
        if result.exits[0].basis == "close":
            raise ValidationError.from_exception_data(
                "post-merge check", [{"type": "missing", "loc": ("events",), "input": {}}]
            )
        return result

    monkeypatch.setattr(llm_module, "_read", check)
    result, _, sent = await play(
        tmp_path, [plan(), {"exit_0_basis": "close", "exit_1_basis": "touch"}, valid()]
    )
    assert result == valid() and len(sent) == 3


async def test_shadow_never_sends_originals_or_sets_any_field(tmp_path):
    j = Mock()
    j.mode.return_value = "shadow"
    j.ask = AsyncMock(return_value=Asked({}, 1))
    p = valid()
    # Reordered rows, plus two identical matches for exit 0: no unique previous basis for that step.
    old = [r | {"status": "waiting"} for r in reversed(p["exits"])]
    old.append(old[1].copy())
    user = (
        evidence.MATERIAL
        + json.dumps({"previous_plan": {"steps": old}, "account": "ACCOUNT-PRIVATE"})
        + " end"
    )
    # Shadow disagrees with the repaired basis of exit 1. Its old basis is never applied.
    r, _, _ = await play(
        tmp_path,
        [plan(), {"exit_0_basis": "close", "exit_1_basis": "touch"}],
        judge=j,
        system=SYSTEM["analyst"].text,
        user=user,
    )
    assert [row["basis"] for row in r["exits"]] == ["close", "touch"]
    state = j.ask.await_args.args[1]
    encoded = json.dumps(state)
    assert "PRIVATE" not in encoded and "110" not in encoded and "120" not in encoded
    assert (
        "exception" in state["change_clues"]
        and "[omitted]" in state["change_clues"]
        and state["all_rows_have_unique_prior"] is False
    )
    assert j.record.call_args.args == ("plan_basis", "shadow")
    assert json.loads(j.record.call_args.kwargs["note"])["prior"] == [None, "close"]


async def test_unavailable_or_slow_observer_does_not_hold_up_result(tmp_path):
    j = Mock()
    j.mode.return_value = "shadow"
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def never(*args):
        started.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    j.ask = never
    async with asyncio.timeout(2):
        result, _, _ = await play(
            tmp_path,
            [plan(), {"exit_0_basis": "touch", "exit_1_basis": "close"}],
            judge=j,
            system=SYSTEM["analyst"].text,
        )
    assert result == valid() and started.is_set() and cancelled.is_set()


async def test_a_changed_model_cannot_be_dispatched_for_field_repair(tmp_path):
    runner = LLM(DEFAULTS["llm"], tmp_path)
    backend = Mock(name="backend")
    backend.name = "model-service"
    backend.assign = AsyncMock(return_value=("different", "high"))
    backend.complete = AsyncMock()
    runner._backends = [backend]
    try:
        with pytest.raises(LLMError):
            await runner._complete(
                "system", "user", {}, "analysis", False, required_model="model-service:first · high"
            )
        backend.complete.assert_not_awaited()
    finally:
        await runner.close()


async def test_broken_shadow_setup_cannot_discard_an_accepted_repair(tmp_path):
    j = Mock()
    j.mode.side_effect = RuntimeError("observer unavailable")
    result, _, sent = await play(
        tmp_path, [plan(), {"exit_0_basis": "touch", "exit_1_basis": "close"}], judge=j
    )
    assert result == valid() and len(sent) == 2


# What follows goes through ``LLM.answer`` and ``told``, as a real analysis does: the plan is one part of
# an answer written in parts, so its writer is told the role's prompt and the plan's own piece.

JUDGMENT_PART = "[The “Judgment” part]"


def shadow_judge():
    j = Mock()
    j.mode.return_value = "shadow"
    j.ask = AsyncMock(return_value=Asked({}, 1))
    return j


async def in_parts(
    tmp_path, judge, *, custom=None, change=None, language=None, during=None, drain=True, task="analysis"
):
    """A whole analysis whose plan first comes without its exit bases; what each writer was told."""
    from advisor import wording
    from advisor.schemas import Analysis

    whole = analysis().model_dump()
    draft = plan() if change is None else plan() | {"change": change}
    told = {}
    if language:
        wording.use(language)
    runner = LLM(DEFAULTS["llm"], tmp_path)
    runner.instruct(custom or {})
    runner.jev = judge

    async def complete(system, prompt, schema, task, research, tools, counsel, **kw):
        keys = set(schema["properties"])
        if all(key.startswith("exit_") for key in keys):
            told["repair"] = system
            if during:
                during(runner)
            reply = {"exit_0_basis": "touch", "exit_1_basis": "close"}
        elif "exits" in keys:
            told["plan"] = system
            reply = draft
        else:
            told["judgment" if "stance" in keys else "horizon"] = system
            reply = {key: whole[key] for key in keys}
        return Reply(json.dumps(reply), tokens=1), "same:model · high"

    runner._complete = complete
    try:
        user = evidence.MATERIAL + json.dumps({"previous_plan": {"steps": []}})
        result, _ = await runner.answer(Analysis, user=user, task=task, research=False)
        if drain:
            await asyncio.gather(*runner._basis_observers)
        return result.model_dump(), told, runner.told(task, "plan")
    finally:
        await runner.close()


def reworded(name, text):
    from advisor.prompts import revised

    return {name: revised(name, text)}


@pytest.mark.parametrize("variant", ["ours", "review", "role_reworded", "english"])
async def test_default_staged_plan_writer_is_observed(tmp_path, variant):
    j = shadow_judge()
    custom = reworded("role_planner", "你是计划专家，回答要短。") if variant == "role_reworded" else None
    result, told, plan_prompt = await in_parts(
        tmp_path,
        j,
        custom=custom,
        language="en" if variant == "english" else None,
        task="review" if variant == "review" else "analysis",
    )
    assert [row["basis"] for row in result["plan"]["exits"]] == ["touch", "close"]
    # The real writer is never told the analyst prompt alone: this is what the old comparison missed.
    assert told["plan"] == told["repair"] == plan_prompt != SYSTEM["analyst"].text
    assert told["plan"] != told["judgment"]
    assert JUDGMENT_PART in told["judgment"] and JUDGMENT_PART not in told["plan"]
    assert ("计划专家，回答要短" in told["plan"]) == (variant == "role_reworded")
    assert ("meant for the reader in English" in told["plan"]) == (variant == "english")
    j.ask.assert_awaited_once()
    assert j.ask.await_args.args[0] == "plan_basis"
    assert j.record.call_args.args == ("plan_basis", "shadow")
    j.skipped.assert_not_called()


@pytest.mark.parametrize("variant", ["rewritten", "added", "changed_back"])
async def test_a_readers_own_analyst_prompt_is_still_not_observed(tmp_path, variant):
    j = shadow_judge()
    text = "只按我的规则写计划。" if variant != "added" else SYSTEM["analyst"].text + "\n\n另外：多写风险。"
    # ``changed_back``: the writer was told the reader's version, which they took back before the
    # observation. What counts is what the writer was told, so that is not observed either.
    result, told, _ = await in_parts(
        tmp_path,
        j,
        custom=reworded("analyst", text),
        during=(lambda runner: runner.instruct({})) if variant == "changed_back" else None,
    )
    assert [row["basis"] for row in result["plan"]["exits"]] == ["touch", "close"]  # the repair itself stands
    assert "我的规则" in told["plan"] or "多写风险" in told["plan"]
    j.ask.assert_not_called()
    j.record.assert_not_called()
    j.skipped.assert_called_once_with("plan_basis", "custom_prompt")


async def test_an_english_plan_gives_the_same_kinds_of_cue_and_keeps_its_own_words_here(tmp_path):
    j = shadow_judge()
    change = "Keeps the previous plan's take-profit, but the ACCOUNT-PRIVATE stop is no longer as before."
    await in_parts(tmp_path, j, change=change, language="en")
    j.ask.assert_awaited_once()
    assert j.ask.await_args.args[1]["change_clues"] == [
        *("retain", "[omitted]", "prior", "[omitted]", "target", "boundary", "exception", "[omitted]"),
        *("stop", "[omitted]", "negation", "retain", "boundary"),
    ]


@pytest.mark.parametrize(
    "change",
    [
        "",
        "Keep the earlier targets, confirm on the close.",
        "Nothing noted on a small stopping point.",  # an English cue is a whole word
        "。，；",
    ],
)
async def test_no_cue_in_our_words_is_not_worth_a_question(tmp_path, change):
    j = shadow_judge()
    result, _, _ = await in_parts(tmp_path, j, change=change)
    assert [row["basis"] for row in result["plan"]["exits"]] == ["touch", "close"]
    j.ask.assert_not_called()
    j.skipped.assert_called_once_with("plan_basis", "missing_evidence")


async def test_observations_in_flight_are_bounded(tmp_path):
    j = shadow_judge()
    held = []

    def crowd(runner):  # as many observations still out as may be; ``close`` gives them up
        held.extend(asyncio.ensure_future(asyncio.sleep(60)) for _ in range(llm_module.BASIS_OBSERVERS))
        runner._basis_observers.update(held)

    async with asyncio.timeout(2):
        result, _, _ = await in_parts(tmp_path, j, during=crowd, drain=False)
    assert [row["basis"] for row in result["plan"]["exits"]] == ["touch", "close"]
    assert len(held) == llm_module.BASIS_OBSERVERS and all(task.cancelled() for task in held)
    j.ask.assert_not_called()
    j.skipped.assert_called_once_with("plan_basis", "too_many")


@pytest.mark.parametrize("variant", ["valid", "other_errors", "never_valid", "other_task", "off"])
async def test_a_plan_that_needed_no_patch_says_so_once(tmp_path, variant):
    j = shadow_judge()
    if variant == "off":
        j.mode.return_value = "off"
    broken = plan() | {"exits": "invalid"}
    replies = {"valid": [valid()], "other_errors": [broken, valid()], "never_valid": [broken] * 3}
    try:
        await play(
            tmp_path,
            replies.get(variant, [valid()]),
            judge=j,
            task="triage" if variant == "other_task" else "analysis",
        )
    except LLMError:
        assert variant == "never_valid"
    j.ask.assert_not_called()
    if variant in ("other_task", "off"):
        j.skipped.assert_not_called()
    else:
        j.skipped.assert_called_once_with("plan_basis", "no_repair")


@pytest.mark.parametrize("judge", ["no_method", "raises"])
async def test_a_judge_that_cannot_count_skips_changes_nothing(tmp_path, judge):
    j = Mock(spec=["mode", "ask", "record"]) if judge == "no_method" else Mock()
    j.mode.return_value = "shadow"
    if judge == "raises":
        j.skipped.side_effect = RuntimeError("ledger unavailable")
    result, _, sent = await play(tmp_path, [valid()], judge=j)
    assert result == valid() and len(sent) == 1
