"""Settings, storage, model plumbing and alert delivery."""

from __future__ import annotations

import asyncio
import copy
import json
import os
import signal
import sqlite3
import stat
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import article
from pydantic import BaseModel, Field, ValidationError

from advisor import __main__ as entry
from advisor import evidence, prompts, schemas, wording
from advisor import llm as llm_module
from advisor.config import Config
from advisor.llm import (
    ATTEMPTS,
    LLM,
    ONE_ATTEMPT,
    READ_PAGE,
    RESEARCH_SECONDS,
    TASKS,
    Job,
    LLMError,
    LLMUnavailable,
    OpencodexBackend,
    Reply,
    _claude_arguments,
    _claude_reply,
    _claude_trace,
    _codex_searches,
    _gathered,
    _Narrator,
    _run,
    allocate,
    choice_problem,
    on_offer,
    strongest,
)
from advisor.narration import Progress, Prose, listening, narrated, tell
from advisor.notify import CHANNELS, Message, channel_defaults, describe_channels, dispatch
from advisor.opencodex import PACKAGE, Opencodex, OpencodexError, catalogue
from advisor.pagereader import KEY_VARIABLE, READS_PER_RUN, PageReader
from advisor.prompts import SYSTEM, advisor_note, language_note, revised
from advisor.schemas import Analysis, Reading, TriageBatch, mended, parts, strict_schema
from advisor.settings import DEFAULTS, MASK, Settings
from advisor.store import Store
from advisor.util import iso, utcnow


def test_settings_persist_only_what_the_user_changed(store, monkeypatch):
    monkeypatch.setenv("ALPACA_API_KEY_ID", "PK-from-env")
    settings = Settings(store, channel_defaults())
    assert settings["sources"]["alpaca_key_id"] == "PK-from-env"

    settings.update(
        {
            "alerts": {"min_importance": "75", "unknown_key": 1},
            "sources": {"alpaca_secret_key": "s3cret-value-123"},
            "channels": {"telegram": {"enabled": True, "bot_token": "123:abcdefghijkl", "chat_id": "42"}},
        }
    )
    assert store.load_settings()["alerts"] == {"min_importance": 75}  # coerced, and nothing else stored
    assert "alpaca_key_id" not in store.load_settings()["sources"]  # env values are never copied in

    public = settings.public()
    assert public["sources"]["alpaca_secret_key"] == MASK + "-123"
    assert public["channels"]["telegram"]["bot_token"].startswith(MASK)
    settings.update({"sources": public["sources"]})  # the client echoes masks back
    assert settings["sources"]["alpaca_secret_key"] == "s3cret-value-123"

    monkeypatch.setenv("ALPACA_API_KEY_ID", "PK-rotated")  # a later .env change still lands
    assert Settings(store, channel_defaults())["sources"]["alpaca_key_id"] == "PK-rotated"
    assert Settings(store, channel_defaults())["alerts"]["min_importance"] == 75


def test_store_deduplicates_clusters_and_collapses_stories(store: Store):
    first = store.add_news(article("a", "Nvidia raises guidance", tier=2))
    assert store.add_news(article("a", "Nvidia raises guidance")) is None  # same uid
    second = store.add_news(article("b", "Nvidia lifts guidance", publisher="Blog", tier=4, cluster_id=first))
    other = store.add_news(article("c", "Tesla recall", symbols=["TSLA"]))
    assert store.news(first)["cluster_id"] == first and store.news(second)["cluster_id"] == first

    collapsed = store.search_news(collapse=True)
    assert {(row["id"], row["coverage"]) for row in collapsed} == {(first, 1), (other, 0)}
    assert len(store.search_news()) == 3
    assert [row["id"] for row in store.search_news(symbol="TSLA")] == [other]
    assert [row["id"] for row in store.search_news(text="lifts")] == [second]

    store.remove_watch("TSLA")
    store.purge_symbol_news("TSLA")
    assert store.news(other) is None


def test_last_pushed_alert_ignores_alerts_that_were_held_back(store: Store):
    base = {"created_at": iso(utcnow()), "level": "notice", "symbol": "NVDA", "title": "t", "body": "b"}
    pushed = store.add_alert(base)
    store.set_alert_deliveries(pushed, {"telegram": "ok"})
    held = store.add_alert(base)
    store.set_alert_deliveries(held, {"held": "处于免打扰时段"})
    assert store.last_pushed_alert("NVDA")["id"] == pushed
    assert store.unread_alerts() == 2
    store.mark_alerts_read()
    assert store.unread_alerts() == 0


def test_cache_expires_and_activity_log_is_bounded(store: Store):
    store.cache_put("k", {"v": 1})
    assert store.cache_get("k", 60) == {"v": 1} and store.cache_get("k", -1) is None
    for index in range(520):
        store.log("test", f"row {index}")
    assert len(store.activity(1000)) <= 450


def test_strict_schema_is_self_contained_and_fully_required():
    schema = strict_schema(Analysis)
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text and '"minimum"' not in text and '"title"' not in text

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "properties" in node:
                assert node["additionalProperties"] is False
                assert node["required"] == list(node["properties"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    assert schema["properties"]["action"]["properties"]["entry_low"]["anyOf"][1] == {"type": "null"}
    assert set(strict_schema(TriageBatch)["properties"]) == {"items"}


class Answer(BaseModel):
    value: int


class Backend:
    def __init__(self, name: str, replies: list[Any], can_research: bool = True) -> None:
        self.name, self.replies, self.calls = name, replies, 0
        self.can_research, self.jobs = can_research, []

    async def assign(self, task: str) -> tuple[str, str]:
        return f"{self.name}-{TASKS[task].tier}", "high"

    async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
        self.calls += 1
        self.jobs.append(job)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply, ("what happened",) if job.research else (), 100)


def make_llm(*backends: Backend) -> LLM:
    llm = LLM(
        copy.deepcopy(DEFAULTS["llm"]) | {"backend": "codex", "concurrency": 1}, Path(tempfile.gettempdir())
    )
    llm._backends = list(backends)
    return llm


async def test_llm_skips_a_backend_that_never_worked_and_retries_bad_output():
    expired = Backend("claude", [LLMError("OAuth session expired")] * 2)
    working = Backend("codex", ['```json\n{"value": "oops"}\n```', '{"value": 7}', '{"value": 8}'])
    llm = make_llm(expired, working)
    assert (await llm.structured(Answer, user="u", task="triage")).value == 7
    assert expired.calls == 1 and working.calls == 2  # one fallback, one validation retry
    assert (await llm.structured(Answer, user="u", task="triage")).value == 8
    assert expired.calls == 1 and llm.status()["backend"] == "codex" and llm.status()["verified"]


async def test_a_slip_of_the_pen_in_an_answer_is_put_right_and_only_a_real_fault_is_asked_for_again():
    class Step(BaseModel):
        note: str
        after: list[str] = Field(default_factory=list, description="列出条件；没有就给空列表")

    class Shape(BaseModel):
        value: int
        first: Step
        steps: list[Step]

    schema = strict_schema(Shape)
    # What the model is shown asks for every field as before: only our own reading of an answer forgives.
    assert schema["properties"]["first"]["required"] == ["note", "after"]
    assert "default" not in json.dumps(schema)
    # A nested object or list handed over as the JSON text of itself is that object or list ...
    twice = json.dumps(json.dumps([{"note": "s", "after": '["e1.a"]'}]))
    slipped = {"value": 2, "first": '{"note": "n"}', "steps": twice}
    assert mended(slipped, schema) == {
        "value": 2,
        "first": {"note": "n"},
        "steps": [{"note": "s", "after": ["e1.a"]}],
    }
    # A brace too many after such a text is the wrapper's own, written twice: the text is read without it.
    assert mended({"value": 2, "first": '{"note": "n"}}', "steps": "[]]"}, schema)["first"] == {"note": "n"}
    # ... and nothing else is touched: what is not that text stays as it came, for validation to refuse.
    broken = {"value": 2, "first": '\n<parameter name="note">n', "steps": [], "stray": "x"}
    assert mended(broken, schema) == broken and mended("3", {"type": "integer"}) == "3"
    two = {"value": 2, "first": '{"note": "n"} {"note": "m"}', "steps": []}
    assert mended(two, schema) == two  # more than one value: not ours to choose between

    backend = Backend("codex", [json.dumps(slipped)] + [json.dumps(broken)] * ATTEMPTS)
    llm = make_llm(backend)
    answer = await llm.structured(Shape, user="u", task="triage")
    assert backend.calls == 1 and answer.first.note == "n"  # put right here, not written again
    assert answer.first.after == [] and answer.steps[0].after == ["e1.a"]  # left out: hangs on nothing
    with pytest.raises(LLMError, match="不符合约定的结构"):
        await llm.structured(Shape, user="u", task="triage")
    assert backend.calls == 1 + ATTEMPTS

    # The plan's own conditions read the same way, and nothing else of a plan may be left out.
    exits = strict_schema(Analysis)["properties"]["plan"]["properties"]["exits"]["items"]
    assert {"after", "until", "basis"} <= set(exits["required"])
    # ... but for the basis of a sale that waits for no price: there it says nothing, and is not asked again.
    at_once = {"kind": "sell", "price": None, "sell_pct": 50, "why": "利空确认", "after": ["e1.a"]}
    assert schemas.Exit.model_validate(at_once).basis == "touch"
    with pytest.raises(ValidationError, match="basis"):  # a stop's basis decides when it is due
        schemas.Exit.model_validate(at_once | {"kind": "stop", "price": 90.0})
    # ... and for the share a stop sells: a stop sells everything by rule, so one that names no share
    # is read as it would be anyway. A target's share is its own to say, and is asked for again.
    assert "sell_pct" in exits["required"]
    stop = {"kind": "stop", "price": 90.0, "basis": "close", "why": "跌破前低"}
    assert schemas.Exit.model_validate(stop).sell_pct == 100
    with pytest.raises(ValidationError, match="sell_pct"):
        schemas.Exit.model_validate(stop | {"kind": "target", "price": 130.0})
    asked: list[str] = []

    class Consulting(Backend):
        async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
            asked.append(user)
            reply = await super().complete(system, user, schema, job)
            opinion = {"advisor": "claude-fable-5-2", "question": "q", "opinion": "先减仓"}
            return reply._replace(advice=(opinion,) if len(asked) == 1 else ())

    llm = make_llm(Consulting("codex", ['{"value": "oops"}', '{"value": 3}']))
    answer, receipt = await llm.answer(Answer, user="u", task="analysis")
    # Asked again from the start, the model is told what the advisors already said: they are not asked twice.
    assert answer.value == 3 and "先减仓" in asked[1] and len(receipt.advice) == 1
    assert "are not to be asked again" in asked[1]


def properties(node: Any) -> int:
    """How many properties a schema has in all: the size its parts are held to."""
    if isinstance(node, list):
        return sum(properties(item) for item in node)
    if not isinstance(node, dict):
        return 0
    return len(node.get("properties", {})) + sum(properties(value) for value in node.values())


def test_the_analysis_is_cut_into_parts_that_a_vendor_will_hold_to_their_schema():
    """Each part of the analysis stays within what Anthropic's structured outputs were measured to take.

    The limit is on the compiled schema and is not published; it was found by asking (a strict tool and
    an output format of a few tokens each, on the API): 53 properties of the judgment's kind were taken
    and 54 refused; of the plan's kind, 45 and 46. To measure again after adding a field, send
    ``strict_schema`` of the part as a strict tool with ``max_tokens`` 16 and see whether it is refused.
    """
    whole = strict_schema(Analysis)
    cut = parts(Analysis)
    assert [(label, under) for label, _, under in cut] == [
        ("判断", ""),
        ("操作计划", "plan"),
        ("长期价值与备忘", ""),
    ]
    written = [name for _, shape, under in cut for name in ([under] if under else shape.model_fields)]
    assert sorted(written) == sorted(Analysis.model_fields) and len(written) == len(set(written))
    assert written[0] == "research"  # the facts first: every later mark like [r2] is a place in that list
    for _, shape, under in cut:  # a part asks for its fields exactly as the whole would
        part = strict_schema(shape)
        if under:  # one field alone is asked for as its own shape, never as one field holding everything
            assert part["properties"] == whole["properties"][under]["properties"]
            continue
        assert part["properties"] == {name: whole["properties"][name] for name in shape.model_fields}
        assert part["required"] == list(shape.model_fields) and part["additionalProperties"] is False
    sizes = [properties(strict_schema(shape)) for _, shape, _ in cut]
    assert sum(sizes) + 1 == properties(whole)  # the plan's own field is the one property not asked for
    # The largest of each kind that was taken: the judgment's, the plan's, the judgment's again.
    assert sizes[0] <= 53 and sizes[1] <= 44 and sizes[2] <= 53, sizes
    assert parts(Answer) == (("", Answer, ""),)  # what is small is answered in one piece


async def test_an_answer_in_parts_is_written_from_its_first_part_and_asked_again_only_where_it_fails(
    monkeypatch,
):
    class Steps(BaseModel):
        first: str

    class Whole(BaseModel):
        verdict: str
        facts: list[str]
        plan: Steps
        memo: int

    cut = (("判断", ("facts", "verdict")), ("计划", "plan"), ("备忘", ("memo",)))
    monkeypatch.setitem(schemas.PARTS, Whole, cut)
    asked: list[tuple[str, Job, str]] = []

    class Parted(Backend):
        """Answers by what it is asked for; ``replies`` is the answers to each part, by its first field."""

        async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
            part = next(iter(schema["properties"]))
            asked.append((part, job, user))
            reply = self.replies[part].pop(0)
            if isinstance(reply, Exception):
                raise reply
            advice = (
                ({"advisor": "claude-fable-5-2", "question": "q", "opinion": "先减仓"},)
                if part == "facts"
                else ()
            )
            return Reply(reply, ("what happened",) if job.research else (), 100, "\n查证备忘", "sol", advice)

    judged = '{"facts": ["f1"], "verdict": "hold"}'
    # The plan is one field of the whole: asked for as its own shape, and put under its field afterwards.
    plans = ['{"first": 7}', '{"first": "wait"}']
    backend = Parted("codex", {"facts": [judged], "first": plans, "memo": ['{"memo": 3}']})  # type: ignore[arg-type]
    stories = [{"ref": f"n{i}"} for i in range(evidence.NEWS_PREVIEW_ROWS["trigger_news"] + 1)]
    material = evidence.MATERIAL + json.dumps({"trigger_news": stories})
    answer, receipt = await make_llm(backend).answer(Whole, user=material, task="analysis")
    assert answer == Whole(verdict="hold", facts=["f1"], plan=Steps(first="wait"), memo=3)
    # The judgment is asked for once; the plan, whose first answer did not hold, twice; the memo once.
    assert [part for part, _, _ in asked] == ["facts", "first", "first", "memo"]
    first, plan, again, memo = asked
    assert (
        first[1].research
        and first[1].counsel
        and prompts.MANY_STORIES in first[2]
        and "this is part 1, “Judgment”" in first[2]
        and "“计划” and “备忘” come in the later parts" in first[2]
    )
    for _, job, user in (plan, again, memo):  # the others only write: no lookups, no advisors
        assert not job.research and not job.counsel
        assert prompts.MANY_STORIES not in user
        assert user.startswith(material + "\n查证备忘") and judged.replace(" ", "") in user
        # ... and what the advisors said to it
        assert "先减仓" in user and "There is no need to ask again in this part" in user
    assert "Now write the part “计划”" in plan[2]
    assert "did not pass the check of its structure" in again[2]
    assert "did not pass the check of its structure" not in memo[2]
    # The receipt is the first part's, with what the whole answer took.
    assert (receipt.searches, receipt.tokens, receipt.memo) == (("what happened",), 400, "\n查证备忘")
    assert len(receipt.advice) == 1

    # A part that never holds fails the answer, and what was spent on it is still on record.
    asked.clear()
    never = {"facts": [judged], "first": ['{"first": 7}'] * ATTEMPTS, "memo": ['{"memo": 3}']}
    backend = Parted("codex", never)  # type: ignore[arg-type]
    llm = make_llm(backend)
    with pytest.raises(LLMError, match="不符合约定的结构"):
        await llm.answer(Whole, user="MATERIAL", task="analysis")
    assert prompts.MANY_STORIES not in asked[0][2]
    usage = next(row["usage"] for row in await llm.plan() if row["task"] == "analysis")
    assert usage["failures"] == 1 and usage["tokens"] >= 100


async def test_parts_written_at_once_are_stopped_together_and_only_one_is_heard(monkeypatch):
    class Whole(BaseModel):
        verdict: str
        plan: str
        memo: int

    cut = (("判断", ("verdict",)), ("计划", ("plan",)), ("备忘", ("memo",)))
    monkeypatch.setitem(schemas.PARTS, Whole, cut)
    heard: dict[str, bool] = {}
    stopped: list[str] = []

    class Slow(Backend):
        async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
            part = next(iter(schema["properties"]))
            heard[part] = listening()
            if part == "plan":
                await asyncio.sleep(0)  # the memo gets its turn while the plan is being written
                raise LLMError("quota")
            if part == "memo":
                try:
                    await asyncio.sleep(60)
                except asyncio.CancelledError:
                    stopped.append(part)
                    raise
            return Reply('{"verdict": "hold"}', (), 10)

    llm = make_llm(Slow("codex", []))
    llm._proven.add("codex")  # a channel that works: its bad moment is the answer's failure
    with narrated(lambda note: None), pytest.raises(LLMError, match="quota"):
        await llm.answer(Whole, user="u", task="analysis")
    assert stopped == ["memo"]  # the run beside the one that failed is not left going
    assert heard == {"verdict": True, "plan": True, "memo": False}  # two at once would be one muddle


async def test_llm_surfaces_errors_from_a_backend_that_normally_works():
    primary = Backend("anthropic", ['{"value": 1}', LLMError("rate limited")])
    spare = Backend("codex", ['{"value": 2}'])
    llm = make_llm(primary, spare)
    await llm.structured(Answer, user="u", task="compaction")
    with pytest.raises(LLMError):  # no silent switch to a different model
        await llm.structured(Answer, user="u", task="compaction")
    assert spare.calls == 0
    usage = next(row["usage"] for row in await llm.plan() if row["task"] == "compaction")
    assert (usage["calls"], usage["failures"], usage["error"]) == (1, 1, "rate limited")

    with pytest.raises(LLMUnavailable):
        await make_llm().structured(Answer, user="u", task="triage")


async def test_every_task_is_told_its_prompt_in_the_readers_wording():
    # Each kind of work has a prompt of ours; the advisors' and each role's shared one belong to no task.
    assert {task for prompt in SYSTEM.values() for task in prompt.tasks} == set(TASKS)
    assert [name for name, prompt in SYSTEM.items() if not prompt.tasks] == [
        "role_lead",
        "role_researcher",
        "role_planner",
        "role_trader",
        "advisor",
    ]

    told: list[str] = []

    class Listening(Backend):
        async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
            told.append(system)
            return await super().complete(system, user, schema, job)

    llm = make_llm(Listening("codex", ['{"value": 1}'] * 4))
    await llm.structured(Answer, user="u", task="analysis")
    await llm.structured(Answer, user="u", task="triage")
    # Each is told its role's shared prompt first (``roles.py``), then its own, then which language to
    # work in and which to write in.
    planner, researcher = SYSTEM["role_planner"].text + "\n\n", SYSTEM["role_researcher"].text + "\n\n"
    screening = researcher + SYSTEM["triage"].text + "\n\n" + language_note("triage")
    assert told == [planner + SYSTEM["analyst"].text + "\n\n" + language_note("analysis"), screening]

    llm.instruct({"analyst": revised("analyst", SYSTEM["analyst"].text + "\n\n我只做长线。")})
    await llm.structured(Answer, user="u", task="review")  # a routine look is the same judgment
    await llm.structured(Answer, user="u", task="triage")
    own = SYSTEM["analyst"].text + "\n\n我只做长线。"
    assert told[2] == planner + own + "\n\n" + language_note("review") and told[3] == screening

    shown = llm.prompts()
    assert list(shown) == list(SYSTEM) and shown["analyst"]["tasks"] == ["深度研判", "定期复评"]
    assert shown["analyst"]["state"] == "added" and shown["analyst"]["text"] == own
    assert "About advisors" in shown["assistant"]["appendix"]
    assert "About advisors" in shown["analyst"]["appendix"]  # the judging tasks are told how to consult too
    # ... and, their answer being written in parts, what each part is told after the material.
    assert "written in 3 parts" in shown["analyst"]["appendix"]
    assert "“Operating plan”" in shown["analyst"]["appendix"]
    assert "written in 3 parts" not in shown["assistant"]["appendix"]
    # The rest are told the languages alone, and the advisors, who belong to no task, which one to answer in.
    assert shown["triage"]["appendix"] == language_note("triage")
    assert shown["advisor"]["tasks"] == [] and shown["advisor"]["appendix"] == advisor_note()
    assert [row["prompt"] for row in await llm.plan()] == [
        "comparison",
        "triage",
        "analyst",
        "analyst",
        "research",
        "reading",
        "compaction",
        "discussion",
        "checkpoint",
        "checkpoint",  # same evidence requirements for the time-sensitive first reading
        "checkpoint_source",
        "event_search",
        "event_corroboration",
        "event_criteria",
        "event_review",
        "event_judge",
        "intraday",
        "calibration_judge",
        "draft_check",
        "gate",
        "brief",
        "allocation",
        "assistant",
    ]


async def test_the_models_page_names_tasks_and_prompts_in_the_readers_language(tmp_path, monkeypatch):
    """What a task is called and is for, and what a prompt is called, settles and leans on, are said where
    they are handed out; a prompt's own wording and what is told after it are the model's and stay as
    written. What the page refuses, and why opencodex cannot be reached, are said in the reader's language."""
    analyst = SYSTEM["analyst"]
    english = {
        TASKS["analysis"].label: "Full analysis",
        TASKS["analysis"].purpose: "The full analysis",
        analyst.title: "Analysis",
        analyst.about: "What the analyst is told",
        analyst.caution: "What leans on it",
        "推理强度只能是 {choices}": "The effort can only be {choices}",
        "提示词不能以 “-” 开头": "A prompt cannot begin with “-”",
        "本机的 opencodex 没有在端口 {port} 上就绪：请先运行 ocx start 或 ocx service start": (
            "The opencodex on this machine is not ready on port {port}"
        ),
    }
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    llm = make_llm(Backend("codex", []))
    chinese, in_chinese = llm.prompts()["analyst"], language_note("analysis")
    assert [chinese[key] for key in ("title", "about", "caution")] == [
        *analyst[:1],
        *analyst[2:3],
        analyst[4],
    ]

    wording.use("en")
    shown = llm.prompts()["analyst"]
    named = [shown[key] for key in ("title", "about", "caution")]
    assert named == ["Analysis", "What the analyst is told", "What leans on it"]
    # A label the table does not have is said in Chinese, never left out.
    assert shown["tasks"] == ["Full analysis", TASKS["review"].label]
    # What the model is told is in English for every reader, but for the language to write to them in.
    assert shown["text"] == chinese["text"] == analyst.text
    in_english = language_note("analysis")
    assert shown["appendix"].endswith(in_english) and chinese["appendix"].endswith(in_chinese)
    assert shown["appendix"].removesuffix(in_english) == chinese["appendix"].removesuffix(in_chinese)
    told = next(row for row in await llm.plan() if row["task"] == "analysis")
    assert (told["label"], told["purpose"]) == ("Full analysis", "The full analysis")
    assert (await llm.counsel())["tasks"][0] == "Full analysis"

    assert choice_problem("m", "ultra") == "The effort can only be low / medium / high / xhigh / max"
    with pytest.raises(ValueError) as refused:
        revised("triage", "--print")
    assert str(refused.value) == "A prompt cannot begin with “-”"

    async def nobody(self: Opencodex, port: int) -> None:
        return None

    monkeypatch.setattr(Opencodex, "_identity", nobody)
    monkeypatch.setattr(Opencodex, "binary", None)
    proxy = Opencodex(tmp_path, {"mode": "shared", "port": 0})
    with pytest.raises(OpencodexError) as unready:
        await proxy.ensure()
    assert str(unready.value) == "The opencodex on this machine is not ready on port 10100"
    await proxy.close()


async def test_research_runs_once_and_only_where_the_task_and_the_backend_allow_it():
    searcher = Backend("codex", ['{"value": "oops"}', '{"value": 3}', '{"value": 5}', '{"value": 6}'])
    llm = make_llm(searcher)
    answer, receipt = await llm.answer(Answer, user="u", task="analysis")
    assert answer.value == 3 and receipt.searches == ("what happened",)
    assert (receipt.model, receipt.tokens) == ("codex:codex-deep · high", 200)
    # The retry repairs the structure, it does not search again.
    assert [job.research for job in searcher.jobs] == [True, False]
    # A task that may search can be told not to; one that may not never does.
    await llm.answer(Answer, user="u", task="review", research=False)
    await llm.answer(Answer, user="u", task="triage", research=True)
    assert [(job.task, job.model, job.research) for job in searcher.jobs[2:]] == [
        ("review", "codex-deep", False),
        ("triage", "codex-fast", False),
    ]

    plain = Backend("openai", ['{"value": 4}'], can_research=False)
    llm = make_llm(plain)
    assert not llm.can_research and not llm.status()["research"]
    assert (await llm.answer(Answer, user="u", task="analysis"))[1].searches == ()
    assert plain.jobs[0].research is False


async def test_tasks_run_in_their_own_lanes_so_a_long_analysis_never_blocks_triage():
    release = asyncio.Event()

    class Slow(Backend):
        async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
            if job.task == "analysis":
                await release.wait()
            return await super().complete(system, user, schema, job)

    llm = make_llm(Slow("codex", ['{"value": 1}'] * 4))  # concurrency 1: one analysis at a time
    stuck = [asyncio.create_task(llm.answer(Answer, user="u", task="analysis")) for _ in range(2)]
    await asyncio.sleep(0)
    quick = await asyncio.wait_for(llm.structured(Answer, user="u", task="triage"), 1)
    tidy = await asyncio.wait_for(llm.structured(Answer, user="u", task="compaction"), 1)
    assert quick.value == tidy.value == 1 and not any(task.done() for task in stuck)
    release.set()
    assert len(await asyncio.gather(*stuck)) == 2


def test_tasks_are_allocated_across_the_models_on_offer():
    offered = [
        "gpt-6-astra", "gpt-6-luna", "gpt-6-luna--fast", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.2-sol--fast",
        "gpt-6.3-astra", "jev-auto", "anthropic/claude-opus-5-5", "anthropic/claude-opus-5-5--fast",
        "anthropic/claude-fable-5-2", "cursor/gemini-4-carbon", "cursor/claude-opus-5-5",
    ]  # fmt: skip
    assert allocate(offered) == {
        "comparison": "gpt-6.3-astra",
        "triage": "gpt-6.3-astra",
        "analysis": "gpt-6.3-astra",
        "review": "gpt-6.3-astra",
        "research": "gpt-6.3-astra",
        "reading": "gpt-6.3-astra",
        "compaction": "gpt-6.3-astra",
        "discussion": "gpt-6.3-astra",
        "checkpoint": "gpt-6.3-astra",
        "checkpoint_fast": "gpt-6.3-astra",
        "checkpoint_source": "gpt-6.3-astra",
        "draft_check": "gpt-6.3-astra",
        "event_search": "gpt-6.3-astra",
        "event_corroboration": "gpt-6.3-astra",
        "event_review": "gpt-6.3-astra",
        "event_criteria": "gpt-6.3-astra",
        "event_judge": "gpt-6.3-astra",  # its yes or no may send a signed order: not the cheapest model's job
        "gate": "gpt-6.3-astra",
        "allocation": "gpt-6.3-astra",
        "brief": "gpt-6.3-astra",
        "assistant": "gpt-6.3-astra",
    }
    assert allocate(["gpt-5.6-luna", "gpt-6-luna"])["triage"] == "gpt-6-luna"  # the newest of a family
    assert allocate(["combo/claude-opus-5-5--fast", "combo/gpt-6.2-sol--fast"]) == {}
    assert allocate(["jev-auto", "anthropic-apikey/claude-opus-5-6"]) == {}
    assert set(allocate(["some-local-model"]).values()) == {"some-local-model"}  # whatever there is
    assert allocate(["cursor/kimi-k3", "x--fast"])["analysis"] == "cursor/kimi-k3" and allocate([]) == {}

    # Advisors are the flagship of each provider, newest first of its family, never a relayed copy.
    assert strongest(offered) == ["anthropic/claude-fable-5-2", "gpt-6.3-astra"]
    assert strongest(["gpt-6.2-sol", "cursor/claude-fable-5"]) == [] and strongest([]) == []

    assert choice_problem("anthropic/claude-fable-5-2[1m]", "max") is None and choice_problem("", "") is None
    assert (
        choice_problem("--dangerously-skip-permissions")
        and choice_problem("a b")
        and choice_problem("m", "ultra")
    )


def test_claude_code_event_stream_yields_the_answer_the_lookups_and_the_tokens():
    def event(kind: str, **fields: Any) -> str:
        return json.dumps({"type": kind, **fields})

    def tool(name: str, **arguments: Any) -> str:
        block = {"type": "tool_use", "name": name, "input": arguments}
        return event("assistant", message={"content": [{"type": "text", "text": "…"}, block]})

    usage = {"gpt-6.2-astra": {"inputTokens": 900, "outputTokens": 80, "cacheReadInputTokens": 20}}
    stream = "\n".join(
        [
            "not json",
            event("system", subtype="init"),
            tool("WebSearch", query="nvidia export hearing"),
            tool("WebFetch", url="https://www.sec.gov/x.htm", prompt="what does it say"),
            tool("WebSearch", query="nvidia export hearing"),
            tool("StructuredOutput", value=3),
            event(
                "result", subtype="success", is_error=False, structured_output={"value": 3}, modelUsage=usage
            ),
        ]
    )
    reply = _claude_reply(stream, "", 0, "gpt-6.2-astra")
    assert json.loads(reply.text) == {"value": 3} and reply.tokens == 1000
    assert reply.searches == ("nvidia export hearing", "https://www.sec.gov/x.htm")
    with pytest.raises(LLMError, match="时间上限"):  # stopped by the clock: no answer, whatever was printed
        _claude_reply(stream, "", None, "gpt-6.2-astra")

    # A model that could not use the output tool but wrote the JSON as text is still heard.
    spoken = _claude_reply(event("result", is_error=False, result='{"value": 4}'), "", 0, "m")
    assert json.loads(spoken.text) == {"value": 4}
    with pytest.raises(LLMError, match="换一个模型"):
        _claude_reply(
            event("result", is_error=True, subtype="error_max_structured_output_retries"), "", 1, "m"
        )
    # An answer Claude Code's own check turned down is handed over as it stands, for whoever asked to
    # read. Such a run reports no usage of its own: what its messages say they read is added up.
    given_up = event("result", is_error=True, subtype="error_max_structured_output_retries", modelUsage={})
    offered = {"type": "tool_use", "name": "StructuredOutput", "input": {"value": "3"}}
    read = {"input_tokens": 700, "cache_read_input_tokens": 10, "output_tokens": 0}
    advisors = {"id": "m2", "content": [offered | {"input": {}}]}  # an advisor's own call is not the answer
    turned_down = "\n".join(
        [
            event("assistant", message={"id": "m1", "usage": read, "content": [{"type": "thinking"}]}),
            event("assistant", message={"id": "m1", "usage": read, "content": [offered]}),
            event("assistant", message=advisors, parent_tool_use_id="a1"),
            given_up,
        ]
    )
    handed_over = _claude_reply(turned_down, "", 1, "m")
    assert json.loads(handed_over.text) == {"value": "3"} and handed_over.tokens == 710
    counted = event("result", is_error=True, subtype="error_max_structured_output_retries", modelUsage=usage)
    assert _claude_reply("\n".join([tool("StructuredOutput", value=3), counted]), "", 1, "m").tokens == 1000
    with pytest.raises(LLMUnavailable, match="Not logged in"):
        _claude_reply(
            event("result", is_error=True, result="Not logged in", api_error_status=401), "", 1, "m"
        )
    with pytest.raises(LLMError, match="boom"):
        _claude_reply("", "boom", 1, "m")

    job = Job("analysis", "anthropic/claude-opus-5-5", "high", True)
    arguments = _claude_arguments("SYSTEM", {"type": "object"}, job)
    assert arguments[arguments.index("--tools") + 1] == "WebSearch,WebFetch"  # the web, and nothing else
    assert arguments[arguments.index("--model") + 1 :] == ["anthropic/claude-opus-5-5", "--effort", "high"]
    quiet = _claude_arguments("SYSTEM", {"type": "object"}, job._replace(research=False, effort=""))
    assert (
        quiet[quiet.index("--tools") + 1] == "" and "--allowedTools" not in quiet and "--effort" not in quiet
    )


def test_a_prompt_too_long_for_a_command_line_is_handed_over_in_a_file(tmp_path):
    job = Job("analysis", "m", "high", False)
    ours = SYSTEM["analyst"].text
    assert len(ours) > llm_module.LONG_ARGUMENT
    arguments = _claude_arguments(ours, {"type": "object"}, job, workdir=tmp_path)
    file = tmp_path / llm_module.PROMPT_FILE
    assert arguments[arguments.index("--system-prompt-file") + 1] == str(file)
    assert file.read_text(encoding="utf-8") == ours
    assert "--system-prompt" not in arguments and ours not in arguments
    file.unlink()
    # A short one is told on the command line, and so is any where the run has no directory of its own.
    for system, workdir in (("SHORT", tmp_path), (ours, None)):
        plain = _claude_arguments(system, {"type": "object"}, job, workdir=workdir)
        assert plain[plain.index("--system-prompt") + 1] == system
        assert "--system-prompt-file" not in plain and not file.exists()


async def test_the_opencodex_channel_follows_settings_and_falls_back_to_its_own_allocation(tmp_path):
    class Proxy:
        binary = "/usr/bin/ocx"

        async def models(self) -> list[dict[str, Any]]:
            return [{"id": name} for name in ("gpt-6-luna", "gpt-6.2-sol", "anthropic/claude-opus-5-5")]

    choices = {
        "triage": {"model": "", "effort": ""},
        "analysis": {"model": "anthropic/claude-fable-5-2", "effort": "max"},
        "review": {"model": "", "effort": "low"},
        "compaction": {"model": "--evil", "effort": ""},  # a malformed saved value is ignored, not passed on
    }
    backend = OpencodexBackend(Proxy(), choices, tmp_path)  # type: ignore[arg-type]
    assert await backend.assign("triage") == ("gpt-6.2-sol", "medium")
    assert await backend.assign("analysis") == ("anthropic/claude-fable-5-2", "max")
    assert await backend.assign("review") == ("gpt-6.2-sol", "low")
    assert await backend.assign("compaction") == ("gpt-6.2-sol", "low")
    assert await backend.assign("reading") == ("gpt-6.2-sol", "low")  # a page is read, not pondered
    assert await backend.recommend("analysis") == ("anthropic/claude-opus-5-5", "high")


async def test_automatic_models_use_direct_subscriptions_even_when_a_chain_has_the_same_head(
    tmp_path, monkeypatch
):
    served = [
        {"id": "gpt-6.2-sol", "owned_by": "openai", "context_window": 872000},
        {"id": "gpt-6.2-astra", "owned_by": "openai"},
        {"id": "jev-auto", "owned_by": "openai"},
        {"id": "combo/opus", "owned_by": "openai"},
        {"id": "combo/spread", "owned_by": "openai"},
        {"id": "anthropic/claude-opus-5-5", "owned_by": "anthropic"},
        {"id": "anthropic/claude-fable-5-2", "owned_by": "anthropic"},
        {"id": "anthropic-apikey/claude-opus-5-5", "owned_by": "anthropic-apikey"},
        {"id": "openai-apikey/gpt-6-luna", "owned_by": "openai-apikey"},
        {"id": "openai-apikey/gpt-7-sol", "owned_by": "openai-apikey"},
    ]
    opus = [
        {"provider": "anthropic", "model": "claude-opus-5-5"},
        {"provider": "anthropic-apikey", "model": "claude-opus-5-5", "metered": True},
    ]
    spread = [{"provider": "openai", "model": "gpt-6.2-sol"}, {"provider": "local", "model": "qwen"}]
    arranged = {  # what ``ocx combo list --json`` says
        "providerBilling": {
            "openai": "subscription",
            "anthropic": "subscription",
            "local": "local",
            "anthropic-apikey": "consent",
            "openai-apikey": "consent",
        },
        "combos": [
            {"id": "jev-auto", "model": "jev-auto", "strategy": "jev", "targets": spread[:1]},
            {"id": "opus", "model": "combo/opus", "strategy": "failover", "targets": opus},
            {"id": "spread", "model": "combo/spread", "strategy": "round-robin", "targets": spread},
        ],
    }
    rows = catalogue(served, arranged)
    by = {row["id"]: row for row in rows}
    assert [row["id"] for row in rows if row["metered"]] == [row["id"] for row in served[-3:]]
    assert by["gpt-6.2-sol"] == {
        "id": "gpt-6.2-sol",
        "provider": "openai",
        "context_window": 872000,
        "subscription": True,
        "metered": False,
    }
    assert by["combo/opus"]["route"] == [
        {"id": "anthropic/claude-opus-5-5", "metered": False, "declared": False},
        {"id": "anthropic-apikey/claude-opus-5-5", "metered": True, "declared": True},
    ]
    assert by["combo/spread"]["strategy"] == "round-robin" and by["combo/spread"]["route"][1] == {
        "id": "local/qwen",
        "metered": False,
        "declared": False,
    }
    assert [step["id"] for step in by["jev-auto"]["route"]] == ["gpt-6.2-sol"]
    # A step nobody marked is still known by its provider: one no subscription covers may be charged for.
    unmarked = {"id": "x", "targets": [{"provider": "openai-apikey", "model": "gpt-7-sol"}]}
    (loose,) = catalogue([{"id": "combo/x"}], arranged | {"combos": [unmarked]})
    assert loose["route"] == [{"id": "openai-apikey/gpt-7-sol", "metered": True, "declared": False}]
    # opencodex could not be asked: nothing is known to cost anything, and nothing stands in for anything.
    assert not any(row["metered"] or "route" in row for row in catalogue(served, None))

    covered, heads = on_offer(rows)
    assert covered == [
        "gpt-6.2-sol",
        "gpt-6.2-astra",
        "anthropic/claude-opus-5-5",
        "anthropic/claude-fable-5-2",
    ]
    assert heads == {"combo/opus": "anthropic/claude-opus-5-5"}  # only a chain tried in order has a head
    plan = allocate(covered)
    # Neither the cheaper model nor the newer one is chosen for the reader: both are billed by use.
    assert plan["triage"] == plan["review"] == "gpt-6.2-sol"
    assert plan["analysis"] == "anthropic/claude-opus-5-5"
    assert on_offer(catalogue(served[-2:], arranged))[0] == []  # paid routes require an explicit choice

    class Proxy:
        async def ensure(self) -> str:
            return "http://127.0.0.1:10101"

        async def models(self) -> list[dict[str, Any]]:
            return rows

    runs: list[list[str]] = []

    async def fake_run(command, prompt, workdir, seconds, environment=None, heard=None):
        runs.append(command)
        return 0, claude_stream(answer={"value": 1}), ""

    monkeypatch.setattr(llm_module, "_run", fake_run)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    counsel = {"enabled": True, "models": [], "effort": "high"}
    backend = OpencodexBackend(Proxy(), {}, tmp_path / "profile", counsel, harness="claude")  # type: ignore[arg-type]
    assert await backend.recommend("analysis") == ("anthropic/claude-opus-5-5", "high")
    assert await backend.recommend("triage") == ("gpt-6.2-sol", "medium")
    assert (await backend.counsel())["suggested"] == ["anthropic/claude-fable-5-2", "gpt-6.2-astra"]
    # An advisor is consulted on the model itself, never on a chain: opencodex follows one chain within
    # a run, and after an advisor's the judge's own could not go on. A chain named as an advisor is the
    # model it begins with - and so is the judge's, which does not consult that model.
    counsel["models"] = ["combo/opus", "gpt-6.2-astra", "anthropic/claude-opus-5-5"]
    assert (await backend.counsel())["models"] == ["anthropic/claude-opus-5-5", "gpt-6.2-astra"]
    # Under Codex an advisor is asked outside the run, so a combo stays what the reader chose.
    codex = OpencodexBackend(Proxy(), {}, tmp_path / "profile", counsel)  # type: ignore[arg-type]
    assert (await codex.counsel())["models"] == ["combo/opus", "gpt-6.2-astra", "anthropic/claude-opus-5-5"]
    assert (await codex.counsel())["combos"] and not (await backend.counsel())["combos"]
    await backend.complete("A", "M", {"type": "object"}, Job("analysis", "gpt-6.2-sol", "high", False))
    agents = json.loads(runs[-1][runs[-1].index("--agents") + 1])
    assert [agent["model"] for agent in agents.values()] == ["anthropic/claude-opus-5-5", "gpt-6.2-astra"]
    await backend.complete("A", "M", {"type": "object"}, Job("analysis", "combo/opus", "high", False))
    agents = json.loads(runs[-1][runs[-1].index("--agents") + 1])
    assert [agent["model"] for agent in agents.values()] == ["gpt-6.2-astra"]


def claude_stream(*lookups: tuple[str, str, str, str], answer: dict[str, Any] | None = None) -> str:
    """A Claude Code event stream: lookups as (tool, argument name, subject, result), then maybe a result."""
    lines = []
    for number, (tool, argument, subject, found) in enumerate(lookups):
        use = {"type": "tool_use", "id": f"t{number}", "name": tool, "input": {argument: subject}}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [use]}}))
        if found:
            result = {
                "type": "tool_result",
                "tool_use_id": f"t{number}",
                "content": [{"type": "text", "text": found}],
            }
            lines.append(json.dumps({"type": "user", "message": {"content": [result]}}))
    if answer is not None:
        usage = {"m": {"inputTokens": 500, "outputTokens": 50}}
        lines.append(
            json.dumps(
                {"type": "result", "is_error": False, "structured_output": answer, "modelUsage": usage}
            )
        )
    return "\n".join(lines)


async def test_research_is_a_bounded_first_step_and_an_interrupted_one_still_counts(tmp_path, monkeypatch):
    class Proxy:
        async def ensure(self) -> str:
            return "http://127.0.0.1:10101"

        async def models(self) -> list[dict[str, Any]]:
            return [{"id": name} for name in ("gpt-6-luna", "gpt-6.2-sol", "anthropic/claude-opus-5-5")]

    runs: list[dict[str, Any]] = []
    script: list[tuple[int | None, str]] = []

    async def fake_run(command, prompt, workdir, seconds, environment=None, heard=None):
        model, tools = command[command.index("--model") + 1], command[command.index("--tools") + 1]
        role = command[command.index("--system-prompt") + 1]
        runs.append(
            {
                "model": model,
                "tools": tools,
                "seconds": seconds,
                "prompt": prompt,
                "role": role,
                "env": environment,
                "command": command,
                "heard": heard,
            }
        )
        code, stream = script.pop(0)
        for line in stream.splitlines() if heard else []:
            heard(line)
        return code, stream, ""

    monkeypatch.setattr(llm_module, "_run", fake_run)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    monkeypatch.setenv("CLAUDE_CODE_SUBAGENT_MODEL", "must-not-leak")
    monkeypatch.setenv("ALPHA_API_KEY", "fixture-only")
    monkeypatch.setenv("SOSO_API_KEY", "fixture-only")
    backend = OpencodexBackend(Proxy(), {}, tmp_path / "profile", harness="claude")  # type: ignore[arg-type]
    job = Job("analysis", "anthropic/claude-opus-5-5", "high", True)

    memo = {
        "findings": [{"claim": "听证定于 12 月 3 日", "source": "参议院", "url": "https://x.gov/h"}],
        "unverified": [],
    }
    looked = ("WebSearch", "query", "senate hearing nvidia", "Hearing on Dec 3")
    script[:] = [(0, claude_stream(looked, answer=memo)), (0, claude_stream(answer={"value": 9}))]
    reply = await backend.complete("ANALYST", "MATERIAL", {"type": "object"}, job)
    assert json.loads(reply.text) == {"value": 9} and reply.tokens == 1100
    assert (
        "--include-partial-messages" not in runs[0]["command"] and runs[0]["heard"] is None
    )  # nobody is following
    assert reply.searches == ("senate hearing nvidia",) and reply.researcher == "gpt-6.2-sol · medium"
    research, verdict = runs
    assert (research["model"], research["tools"], research["seconds"]) == (
        "gpt-6.2-sol",
        "WebSearch,WebFetch",
        RESEARCH_SECONDS,
    )
    assert (
        research["role"] != "ANALYST" and "MATERIAL" in research["prompt"]
    )  # the researcher has its own brief
    assert (verdict["model"], verdict["tools"], verdict["role"]) == (
        "anthropic/claude-opus-5-5",
        "",
        "ANALYST",
    )
    # A run that only answers stops at the first answer Claude Code turns down, which is then read here;
    # one that looked things up keeps Claude Code's own retries, or the lookups would be made again.
    assert verdict["env"] | ONE_ATTEMPT == verdict["env"] and not ONE_ATTEMPT.keys() & research["env"].keys()
    assert "听证定于 12 月 3 日" in verdict["prompt"] and "The web research is done" in reply.memo
    environment = verdict["env"]
    for env in (environment, research["env"]):
        assert "ALPHA_API_KEY" not in env and "SOSO_API_KEY" not in env
    assert (
        environment["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:10101"
        and "ANTHROPIC_API_KEY" not in environment
    )
    assert (
        environment["CLAUDE_CONFIG_DIR"] == str(tmp_path / "profile")
        and "CLAUDE_CODE_SUBAGENT_MODEL" not in environment
    )
    assert environment["ANTHROPIC_SMALL_FAST_MODEL"] == "gpt-6.2-sol"  # the page reader

    # The clock runs out mid-research: what the searches had brought back is handed on, not thrown away.
    runs.clear()
    pending = ("WebFetch", "url", "https://slow.example/page", "")
    script[:] = [(None, claude_stream(looked, pending)), (0, claude_stream(answer={"value": 5}))]
    reply = await backend.complete("ANALYST", "MATERIAL", {"type": "object"}, job)
    assert json.loads(reply.text) == {"value": 5} and reply.searches == (
        "senate hearing nvidia",
        "https://slow.example/page",
    )
    assert "The web research was not finished" in runs[1]["prompt"]
    assert "Hearing on Dec 3" in runs[1]["prompt"]

    # Research that found nothing does not sink the analysis either; a judgment that fails does.
    script[:] = [(1, ""), (0, claude_stream(answer={"value": 6}))]
    reply = await backend.complete("ANALYST", "MATERIAL", {"type": "object"}, job)
    assert "from the material alone" in reply.memo and json.loads(reply.text) == {"value": 6}
    script[:] = [(0, claude_stream(answer=memo)), (None, "")]
    with pytest.raises(LLMError, match="时间上限"):
        await backend.complete("ANALYST", "MATERIAL", {"type": "object"}, job)

    # Without research there is one run, and a retry carries the memo instead of searching again.
    runs.clear()
    script[:] = [(0, claude_stream(answer={"value": 7}))]
    await backend.complete("ANALYST", "MATERIAL", {"type": "object"}, job._replace(research=False))
    assert len(runs) == 1 and runs[0]["tools"] == ""

    # Followed by a reader, each run is announced, speaks as it writes, and tells its lookups as they happen.
    runs.clear()
    notes: list[dict[str, Any]] = []
    script[:] = [(0, claude_stream(looked, answer=memo)), (0, claude_stream(answer={"value": 8}))]
    with narrated(notes.append):
        await backend.complete("ANALYST", "MATERIAL", {"type": "object"}, job)
    assert all("--include-partial-messages" in run["command"] for run in runs)
    assert [(note["kind"], note["text"], note.get("model")) for note in notes] == [
        ("call", "联网查证", "gpt-6.2-sol"),
        ("search", "senate hearing nvidia", None),
        ("call", "作答", "anthropic/claude-opus-5-5"),
    ]

    lookups = _claude_trace(claude_stream(looked, pending))[1]
    assert _gathered(lookups) == "[senate hearing nvidia]\nHearing on Dec 3"


def consultation(advisor: str, question: str, opinion: str, number: int = 0) -> list[str]:
    """The events of one Agent call as Claude Code prints them, the hand-back frame included."""
    use = {
        "type": "tool_use",
        "id": f"a{number}",
        "name": "Agent",
        "input": {"subagent_type": advisor, "prompt": question},
    }
    framed = (
        "[Subagent hand-back] The text below is the final report of a subagent. The report follows:\n"
        + "\n".join(f"  {line}" for line in opinion.splitlines())
        + "\nagentId: abc123\n<usage>subagent_tokens: 577</usage>"
    )
    result = {
        "type": "tool_result",
        "tool_use_id": f"a{number}",
        "content": [{"type": "text", "text": framed}],
    }
    return [
        json.dumps({"type": "assistant", "message": {"content": [use]}}),
        json.dumps({"type": "user", "message": {"content": [result]}}),
    ]


async def test_only_advised_tasks_may_consult_advisors_and_what_was_said_is_kept(tmp_path, monkeypatch):
    class Proxy:
        async def ensure(self) -> str:
            return "http://127.0.0.1:10101"

        async def models(self) -> list[dict[str, Any]]:
            names = (
                "gpt-6.2-sol",
                "gpt-6.2-astra",
                "anthropic/claude-opus-5-5",
                "anthropic/claude-fable-5-2",
            )
            return [{"id": name} for name in names]

    runs: list[list[str]] = []
    streams: list[str] = []

    async def fake_run(command, prompt, workdir, seconds, environment=None, heard=None):
        runs.append(
            [
                *command,
                f"seconds={seconds}",
                f"background={environment['CLAUDE_CODE_DISABLE_BACKGROUND_TASKS']}",
            ]
        )
        return 0, streams.pop(0), ""

    def flag(command: list[str], name: str) -> str:
        return command[command.index(name) + 1]

    monkeypatch.setattr(llm_module, "_run", fake_run)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    counsel = {"enabled": True, "models": [], "effort": "max"}
    wording = {
        "advisor": "ADVISOR, AS THE READER WORDED IT",
        "research": "RESEARCHER, AS THE READER WORDED IT",
    }
    backend = OpencodexBackend(Proxy(), {}, tmp_path / "profile", counsel, wording.get, harness="claude")  # type: ignore[arg-type]
    answer = claude_stream(answer={"value": 1})

    # The judge is offered the strongest model of each family, at the advisors' effort, and nothing else.
    asked = "要判断：听证前买不买。我倾向等，但拿不准。"
    heard = consultation("advisor-gpt-6-2-astra", asked, "等听证后再买。\n理由：三天的机会成本很小。")
    streams[:] = ["\n".join([*heard, answer])]
    reply = await backend.complete(
        "ANALYST", "MATERIAL", {"type": "object"}, Job("analysis", "anthropic/claude-opus-5-5", "high", False)
    )
    agents = json.loads(flag(runs[-1], "--agents"))
    assert {name: agent["model"] for name, agent in agents.items()} == {
        "advisor-anthropic-claude-fable-5-2": "anthropic/claude-fable-5-2",
        "advisor-gpt-6-2-astra": "gpt-6.2-astra",
    }
    assert all(agent["effort"] == "max" and agent["tools"] == [] for agent in agents.values())
    # The page shows what they were asked and said, so they answer in the reader's language.
    assert {agent["prompt"] for agent in agents.values()} == {
        f"ADVISOR, AS THE READER WORDED IT\n\n{advisor_note()}"
    }
    assert "think in English. Write your answer in Simplified Chinese" in advisor_note()
    assert (
        flag(runs[-1], "--tools") == "Agent" and "background=1" in runs[-1] and "seconds=1020.0" in runs[-1]
    )
    told = flag(runs[-1], "--system-prompt")
    assert "About advisors" in told and "advisor-gpt-6-2-astra (gpt-6.2-astra)" in told
    assert reply.advice == (
        {
            "advisor": "gpt-6.2-astra",
            "question": asked,
            "opinion": "等听证后再买。\n理由：三天的机会成本很小。",
        },
    )
    assert reply.searches == ()  # a consultation is not a web lookup
    # How readily it asks is the reader's choice, told in words: by the weight of the call unless they
    # say otherwise - one advisor for a stance that changes or a holder told to sell, two for a
    # reversal, none for advice it merely keeps - and never something done for it.
    assert "you must consult at that grade before you conclude" in told and "previous_advice" in told
    assert "Consult every time" not in told and "you are only keeping the earlier advice" in told
    assert "neither “not held” nor “account position unknown” counts as holding" in told

    # The judge is never its own advisor; a chosen list replaces the automatic one.
    counsel["when"] = "always"
    streams[:] = [answer]
    await backend.complete(
        "A", "M", {"type": "object"}, Job("review", "anthropic/claude-fable-5-2", "medium", False)
    )
    assert list(json.loads(flag(runs[-1], "--agents"))) == ["advisor-gpt-6-2-astra"]
    assert "Consult every time before you conclude" in flag(runs[-1], "--system-prompt")
    counsel["models"] = ["anthropic/claude-opus-5-5", "--bad"]
    assert (await backend.counsel())["models"] == ["anthropic/claude-opus-5-5"]

    # The assistant keeps its own read-only MCP tools and web access in the same bounded run.
    counsel["models"] = ["ANTHROPIC/CLAUDE-OPUS-5-5--fast", "gpt-6.2-astra"]
    door = SimpleNamespace(
        server={"type": "http", "url": "http://127.0.0.1:8600/mcp/tools"},
        names=("account",),
        environment={},
    )
    streams[:] = ["\n".join([*heard, answer])]
    before = len(runs)
    job = Job("assistant", "anthropic/claude-opus-5-5", "medium", True, door)
    reply = await backend.complete("ASSISTANT", "CONVERSATION", {"type": "object"}, job)
    assert len(runs) == before + 1
    command = runs[-1]
    assert flag(command, "--tools") == "WebSearch,WebFetch,Agent"
    assert flag(command, "--allowedTools").split(",") == [
        "WebSearch",
        "WebFetch",
        "Agent(advisor-gpt-6-2-astra)",
        "mcp__dashboard__account",
    ]
    assert flag(command, "--permission-mode") == "dontAsk" and "seconds=1320.0" in command
    assert json.loads(flag(command, "--mcp-config")) == {"mcpServers": {"dashboard": door.server}}
    (agent,) = json.loads(flag(command, "--agents")).values()
    assert agent["tools"] == [] and agent["disallowedTools"] == ["mcp__*"]
    assert agent["prompt"].endswith(advisor_note())  # the reader is shown what was asked and said
    assert reply.advice[0]["advisor"] == "gpt-6.2-astra"
    # Its questions are no judgment about a stock: whatever the reader chose, it asks on hard cases only.
    told = flag(command, "--system-prompt")
    assert "In most cases you should conclude directly" in told and "Consult every time" not in told
    counsel["when"] = "hard"
    assert (await backend.counsel())["when"] == "hard" and llm_module.consult_when("sometimes") == "weighty"

    counsel["models"] = [job.model]
    streams[:] = [answer]
    await backend.complete("ASSISTANT", "CONVERSATION", {"type": "object"}, job)
    assert "--agents" not in runs[-1] and "seconds=900.0" in runs[-1]
    assert flag(runs[-1], "--tools") == "WebSearch,WebFetch"

    # Triage, consolidation and the research step never get advisors; nor does anyone once it is switched off.
    for other_job in (
        Job("triage", "gpt-6.2-sol", "low", False),
        Job("compaction", "gpt-6.2-sol", "medium", False),
    ):
        streams[:] = [answer]
        await backend.complete("S", "M", {"type": "object"}, other_job)
        assert (
            "--agents" not in runs[-1]
            and flag(runs[-1], "--tools") == ""
            and "About advisors" not in flag(runs[-1], "--system-prompt")
        )
    streams[:] = [claude_stream(answer={"findings": [], "unverified": []}), answer]
    await backend.complete("S", "M", {"type": "object"}, Job("analysis", "gpt-6.2-sol", "high", True))
    assert (
        "--agents" not in runs[-2] and "--agents" in runs[-1]
    )  # research first, without advisors; then the judgment
    assert flag(runs[-2], "--system-prompt") == "RESEARCHER, AS THE READER WORDED IT"
    # A later part of an answer written in parts does not ask: the first part did the asking.
    streams[:] = [answer]
    later = Job("analysis", "gpt-6.2-sol", "high", False, counsel=False)
    await backend.complete("S", "M", {"type": "object"}, later)
    assert "--agents" not in runs[-1] and "seconds=600.0" in runs[-1]
    counsel["enabled"] = False
    streams[:] = [answer]
    await backend.complete("S", "M", {"type": "object"}, Job("analysis", "gpt-6.2-sol", "high", False))
    assert "--agents" not in runs[-1] and "seconds=600.0" in runs[-1]
    streams[:] = [answer]
    await backend.complete("ASSISTANT", "CONVERSATION", {"type": "object"}, job)
    assert "--agents" not in runs[-1] and "seconds=900.0" in runs[-1]


class Site:
    """A public web site of one page, and a record of who asked for it."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.headers["host"] + request.url.path)
        if request.url.path == "/members":
            return httpx.Response(403)
        page = "<p>The witness will be: Mr. Jensen Huang, President and Chief Executive Officer.</p>" * 5
        return httpx.Response(200, headers={"content-type": "text/html"}, text=page)

    async def lookup(self, host: str) -> list[str]:
        return ["93.184.216.34"]


class Reads:
    """Stands in for ``LLM`` when all that is asked of it is to read a page."""

    def __init__(self) -> None:
        self.shown: list[tuple[str, str]] = []

    async def answer(
        self, schema_model: type, *, user: str, task: str, research: bool | None = None, **_: Any
    ) -> Any:
        self.shown.append((task, user))
        return Reading(answer=" 证人是黄仁勋。“The witness will be: Mr. Jensen Huang” "), llm_module.Receipt(
            "sol", (), 2.0, 700
        )


async def test_the_page_reader_answers_a_research_run_and_only_while_it_lasts():
    site, model = Site(), Reads()
    reader = PageReader(
        model, "http://127.0.0.1:8600/mcp/pages", lambda: "ua",
        transport=httpx.MockTransport(site), lookup=site.lookup,
    )  # fmt: skip

    def call(number: int, method: str, **params: Any) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": number, "method": method, "params": params}

    def ask(number: int, **arguments: Any) -> dict[str, Any]:
        return call(number, "tools/call", name="read_page", arguments=arguments)

    assert reader.door("Bearer anything") is None  # nobody is researching: there is no way in
    async with reader.session() as door:
        key = door.environment[KEY_VARIABLE]
        # Claude Code is told where the key is, never the key: a command line can be read by others.
        assert door.server["headers"] == {"Authorization": "Bearer ${ADVISOR_PAGES_KEY}"}
        assert door.server["url"].endswith("/mcp/pages") and key not in json.dumps(door.server)
        assert reader.door(f"Bearer {key}") is door and reader.door(key) is None
        assert reader.door("Bearer " + key[:-1]) is None

        # A client of a newer revision asks to discover us first; told no, it greets us in ours.
        assert (await reader.answer(door, call(0, "server/discover")))["error"]["code"] == -32601
        hello = (await reader.answer(door, call(1, "initialize", protocolVersion="2025-06-18")))["result"]
        assert hello["protocolVersion"] == "2025-06-18" and hello["capabilities"] == {"tools": {}}
        assert (await reader.answer(door, call(1, "initialize", protocolVersion="1999-01-01")))["result"][
            "protocolVersion"
        ] == "2025-11-25"
        assert await reader.answer(door, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
        assert (await reader.answer(door, call(2, "ping")))["result"] == {}
        tools = (await reader.answer(door, call(3, "tools/list")))["result"]["tools"]
        assert [tool["name"] for tool in tools] == ["read_page"] and READ_PAGE == "mcp__pages__read_page"
        assert tools[0]["inputSchema"]["required"] == ["url", "question"]

        # The page is fetched here and put, with the researcher's question, to the reading task.
        read = await reader.answer(
            door, ask(4, url="https://www.banking.senate.gov/h", question="证人是谁？")
        )
        assert read == {
            "jsonrpc": "2.0",
            "id": 4,
            "result": {
                "content": [
                    {"type": "text", "text": "证人是黄仁勋。“The witness will be: Mr. Jensen Huang”"}
                ],
                "isError": False,
            },
        }
        task, shown = model.shown[0]
        # The page first and the question after it: a page asked about twice begins the same way.
        assert task == "reading" and shown.startswith("Page address: https://www.banking.senate.gov/h\n")
        assert shown.endswith("\n---\n\nQuestion to answer: 证人是谁？")
        assert "The witness will be: Mr. Jensen Huang, President" in shown
        assert (door.reads, door.tokens) == (1, 700)  # what reading cost is the research run's to report

        # A page that cannot be read costs no model call, and the researcher is told why.
        for number, unreadable in enumerate(
            ("https://club.example.com/members", "http://127.0.0.1/"), start=5
        ):
            failed = (await reader.answer(door, ask(number, url=unreadable, question="?")))["result"]
            assert failed["isError"] and failed["content"][0]["text"].startswith("This page cannot be read: ")
        assert (await reader.answer(door, ask(7, url="https://x.example.com/")))["result"]["isError"]
        assert len(model.shown) == 1 and site.asked == [
            "www.banking.senate.gov/h",
            "club.example.com/members",
        ]

        # A run that keeps asking is stopped: it has lost its way.
        door.reads = READS_PER_RUN
        over = (
            await reader.answer(door, ask(8, url="https://www.banking.senate.gov/h", question="再读一次"))
        )["result"]
        assert (
            over["isError"] and "cannot read any more" in over["content"][0]["text"] and len(model.shown) == 1
        )
    assert reader.door(f"Bearer {key}") is None  # the run is over, and so is its key
    await reader.close()


async def test_a_research_run_reads_pages_with_the_dashboards_reader_not_claude_codes(tmp_path, monkeypatch):
    class Proxy:
        async def ensure(self) -> str:
            return "http://127.0.0.1:10101"

        async def models(self) -> list[dict[str, Any]]:
            return [{"id": name} for name in ("gpt-6.2-sol", "anthropic/claude-opus-5-5")]

    reader = PageReader(Reads(), "http://127.0.0.1:8600/mcp/pages", lambda: "ua")
    runs: list[tuple[list[str], dict[str, str]]] = []
    memo = {
        "findings": [{"claim": "证人是黄仁勋", "source": "参议院", "url": "https://x.gov/h", "quote": ""}]
    }
    read = (READ_PAGE, "url", "https://x.gov/h", "证人是黄仁勋。“The witness will be: Mr. Jensen Huang”")
    streams = [claude_stream(read, answer=memo | {"unverified": []}), claude_stream(answer={"value": 9})]

    async def fake_run(command, prompt, workdir, seconds, environment=None, heard=None):
        runs.append((command, environment))
        if door := reader.door("Bearer " + environment.get(KEY_VARIABLE, "")):
            door.tokens += 700  # the run had a page read while it was going
        return 0, streams.pop(0), ""

    def flag(command: list[str], name: str) -> str:
        return command[command.index(name) + 1]

    monkeypatch.setattr(llm_module, "_run", fake_run)
    monkeypatch.setattr(llm_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    backend = OpencodexBackend(Proxy(), {}, tmp_path / "profile", pages=lambda: reader, harness="claude")  # type: ignore[arg-type]
    reply = await backend.complete(
        "ANALYST", "MATERIAL", {"type": "object"}, Job("analysis", "anthropic/claude-opus-5-5", "high", True)
    )
    (research, research_env), (verdict, verdict_env) = runs
    # The researcher searches with Claude Code and reads with us: Claude Code's page tool is not offered.
    assert flag(research, "--tools") == "WebSearch"
    assert flag(research, "--allowedTools") == "WebSearch,mcp__pages__read_page"
    server = json.loads(flag(research, "--mcp-config"))["mcpServers"]["pages"]
    assert server["url"] == "http://127.0.0.1:8600/mcp/pages" and "--strict-mcp-config" in research
    assert research_env[KEY_VARIABLE] not in " ".join(research)  # the key travels in the environment only
    # The judgment gets no door and no key, and the door is shut once the research is over.
    assert "--mcp-config" not in verdict and KEY_VARIABLE not in verdict_env
    assert reader.door("Bearer " + research_env[KEY_VARIABLE]) is None
    # What was read is on record as a lookup, and what reading it cost is part of the bill.
    assert reply.searches == ("https://x.gov/h",) and reply.tokens == 550 + 700 + 550
    assert "证人是黄仁勋" in reply.memo
    await reader.close()

    # With no page reader (another embedding, a test), research falls back to Claude Code's page tool.
    alone = _claude_arguments("S", {"type": "object"}, Job("research", "gpt-6.2-sol", "medium", True))
    assert flag(alone, "--tools") == "WebSearch,WebFetch" and "--mcp-config" not in alone


async def test_a_retry_after_malformed_output_keeps_the_research(tmp_path):
    class Researching(Backend):
        async def complete(self, system: str, user: str, schema: dict, job: Job) -> Reply:
            reply = await super().complete(system, user, schema, job)
            return reply._replace(memo="\n\nMEMO", researcher="sol") if job.research else reply

    backend = Researching("opencodex", ['{"value": "oops"}', '{"value": 3}'])
    prompts: list[str] = []
    original = backend.complete

    async def spy(system: str, user: str, schema: dict, job: Job) -> Reply:
        prompts.append(user)
        return await original(system, user, schema, job)

    backend.complete = spy  # type: ignore[method-assign]
    answer, receipt = await make_llm(backend).answer(Answer, user="u", task="analysis")
    assert answer.value == 3 and receipt.researcher == "sol"
    assert receipt.memo == "\n\nMEMO"  # the caller can check a quoted passage against what was read
    assert prompts[0] == "u" and prompts[1].startswith("u\n\nMEMO\n\nThe last output did not pass")


async def test_the_runner_returns_what_a_stopped_process_had_already_said(tmp_path):
    code, stdout, stderr = await _run(["sh", "-c", "cat; echo done >&2"], "hello", tmp_path, 10)
    assert (code, stdout, stderr.strip()) == (0, "hello", "done")
    code, stdout, _ = await _run(["sh", "-c", "cat; echo partial; exec sleep 30"], "x", tmp_path, 1.0)
    assert code is None and stdout == "xpartial\n"  # stopped at the limit, output kept
    code, _, _ = await _run(["sh", "-c", "exit 3"], "", tmp_path, 10)
    assert code == 3
    with pytest.raises(LLMError, match="无法启动 no-such-model-tool"):  # a failed call, not a crash
        await _run(["/nowhere/no-such-model-tool"], "", tmp_path, 10)


async def test_a_run_is_heard_line_by_line_while_it_is_still_going(tmp_path):
    heard: list[tuple[str, bool]] = []
    script = "echo first; sleep 0.4; echo second; printf 'no newline'"
    running = asyncio.ensure_future(
        _run(["sh", "-c", script], "", tmp_path, 10, heard=lambda line: heard.append(line))
    )
    await asyncio.sleep(0.2)
    assert heard == ["first"] and not running.done()  # told at once, not when the process has finished
    code, stdout, _ = await running
    assert (code, stdout) == (0, "first\nsecond\nno newline") and heard == ["first", "second"]
    # a line of any length arrives whole, and a listener that fails never fails the run
    long = "x" * 300_000
    code, stdout, _ = await _run(["sh", "-c", "cat"], f"{long}\nend\n", tmp_path, 10, heard=heard.append)
    assert code == 0 and heard[-2:] == [long, "end"]

    def broken(line: str) -> None:
        raise RuntimeError("listener bug")

    assert (await _run(["sh", "-c", "echo fine"], "", tmp_path, 10, heard=broken))[:2] == (0, "fine\n")


def test_the_prose_of_an_answer_is_read_out_of_its_json_as_it_is_written():
    answer = json.dumps(
        {
            "stance": "hold",
            "headline": "继续持有，回调再加仓",
            "conviction": 62,
            "event": {
                "what": "Q3 revenue beat guidance by a wide margin",
                "when": "2026-11-19",
                "ticker": "NVDA",
            },
            "sources": ["https://example.com/a-very-long-address/that-goes-on-and-on.html"],
            "notes": ['他说："等一等"\n第二行', "ok", "a_code_without_spaces_but_rather_longer_than_one"],
            "emoji": "😀 好",
        },
        ensure_ascii=False,
    ).replace("😀", "\\ud83d\\ude00")
    whole = Prose().feed(answer)
    assert whole.splitlines() == [
        "继续持有，回调再加仓",
        "Q3 revenue beat guidance by a wide margin",
        '他说："等一等"',
        "第二行",
        "a_code_without_spaces_but_rather_longer_than_one",
        "😀 好",
    ]  # no keys, no numbers, no codes ("hold", a date, a ticker, "ok") and no links
    for size in (1, 2, 3, 7):  # however the answer is cut into pieces, the same words come out
        reader = Prose()
        assert "".join(reader.feed(answer[at : at + size]) for at in range(0, len(answer), size)) == whole
    assert (
        Prose().feed('{"summary": "基本面没') == "基本面没"
    )  # words are passed on before their sentence ends
    assert Prose().feed('{"stance": "ho') == ""  # what may yet turn out to be a code is held back


def test_a_claude_code_run_is_told_as_it_goes():
    def event(kind: str, **body: Any) -> str:
        return json.dumps(
            {"type": "stream_event", "event": {"type": kind, **body}, "parent_tool_use_id": None}
        )

    def delta(index: int, **given: Any) -> str:
        return event("content_block_delta", index=index, delta=given)

    def asked(tool: str, **given: Any) -> str:
        block = {"type": "tool_use", "id": "t", "name": tool, "input": given}
        return json.dumps({"type": "assistant", "message": {"content": [block]}})

    lines = [
        '{"type": "system", "subtype": "init"}',
        "not json at all",
        event("content_block_start", index=0, content_block={"type": "text", "text": ""}),
        delta(0, type="text_delta", text="先查一下"),
        delta(0, type="text_delta", text="听证的日期。"),
        event("content_block_stop", index=0),
        event(
            "content_block_start",
            index=1,
            content_block={"type": "tool_use", "name": "WebSearch", "input": {}},
        ),
        delta(
            1, type="input_json_delta", partial_json='{"query": "senate hearing'
        ),  # a lookup is not the answer
        event("content_block_stop", index=1),
        asked("WebSearch", query="senate hearing nvidia"),
        asked(READ_PAGE, url="https://x.gov/h", question="哪一天？"),
        asked("Agent", subagent_type="advisor-sol", prompt="估值是不是主要矛盾？"),
        asked("Agent", subagent_type="Explore", prompt="unexpected built-in agent"),
        json.dumps(
            json.loads(delta(0, type="text_delta", text="顾问自己的内部输出")) | {"parent_tool_use_id": "t"}
        ),
        event("content_block_start", index=2, content_block={"type": "thinking", "thinking": ""}),
        delta(2, type="thinking_delta", thinking="两种读法都说得通…"),
        event("content_block_stop", index=2),
        event(
            "content_block_start",
            index=3,
            content_block={"type": "tool_use", "name": "StructuredOutput", "input": {}},
        ),
        delta(3, type="input_json_delta", partial_json='{"stance": "hold", "summary": "基本面'),
        delta(3, type="input_json_delta", partial_json='没有变化"}'),
        event("content_block_stop", index=3),
        '{"type": "result", "is_error": false}',
    ]
    notes: list[dict[str, Any]] = []
    narrator = _Narrator({"advisor-sol": "gpt-6.2-sol"})
    assert not listening()
    for line in lines:  # nobody listening: nothing is told, and nothing breaks
        narrator.hear(line)
    with narrated(notes.append):
        assert listening()
        narrator = _Narrator({"advisor-sol": "gpt-6.2-sol"})
        for line in lines:
            narrator.hear(line)
        tell("stage", "收尾")
    assert not listening()
    steps = [(note["kind"], note["text"]) for note in notes if note["kind"] != "say"]
    assert steps == [
        ("search", "senate hearing nvidia"),
        ("read", "https://x.gov/h"),
        ("ask", "估值是不是主要矛盾？"),
        ("stage", "收尾"),
    ]
    assert next(note for note in notes if note["kind"] == "ask")["who"] == "gpt-6.2-sol"
    said = "".join(note["text"] for note in notes if note["kind"] == "say")
    assert (
        said == "先查一下听证的日期。\n\n两种读法都说得通…\n基本面没有变化\n"
    )  # words only: no query, no JSON

    def failing(note: dict[str, Any]) -> None:
        raise RuntimeError("listener bug")

    with narrated(failing):
        tell("stage", "没有人因此失败")
    live = _claude_arguments("S", {"type": "object"}, Job("analysis", "m", "high", False), live=True)
    quiet = _claude_arguments("S", {"type": "object"}, Job("analysis", "m", "high", False))
    assert "--include-partial-messages" in live and "--include-partial-messages" not in quiet


async def test_what_work_has_said_is_kept_and_passed_on_a_few_times_a_second(monkeypatch):
    sent: list[dict[str, Any]] = []
    progress = Progress(sent.append)
    progress.hear({"kind": "task", "text": "深度研判"})
    progress.hear({"kind": "call", "text": "联网查证", "model": "sol"})
    progress.hear({"kind": "search", "text": "q" * 1000})
    assert [change["step"]["n"] for change in sent] == [0, 1, 2] and len(sent[2]["step"]["text"]) == 900
    for piece in "一二三四五":
        progress.hear({"kind": "say", "text": piece})
    assert [change["writing"] for change in sent[3:]] == ["一"]  # the first at once, the rest held back
    await asyncio.sleep(0.4)
    assert [change["writing"] for change in sent[3:]] == ["一", "一二三四五"]  # and then all of it, once
    view = progress.view()
    assert [step["kind"] for step in view["steps"]] == ["task", "call", "search"] and view[
        "writing"
    ] == "一二三四五"
    progress.hear({"kind": "read", "text": "https://x.gov/h"})
    assert sent[-1]["writing"] == "一二三四五"  # a lookup does not end what the model was saying
    progress.hear({"kind": "call", "text": "作答", "model": "opus"})
    assert sent[-1]["writing"] == "" and progress.view()["writing"] == ""  # another model starts afresh
    progress.hear({"kind": "say", "text": "x" * 5000})
    assert len(progress.view()["writing"]) == 1600  # only the last of a long answer is kept
    progress.hear({"kind": "say", "text": "y"})
    progress.close()  # the work is over: nothing is passed on afterwards
    count = len(sent)
    await asyncio.sleep(0.4)
    assert len(sent) == count


async def test_opencodex_is_found_or_started_but_never_mistaken_for_someone_elses(tmp_path, monkeypatch):
    answering: dict[int, dict[str, Any]] = {}
    signalled: list[tuple[int, int]] = []

    async def identity(self: Opencodex, port: int) -> dict[str, Any] | None:
        return answering.get(port)

    monkeypatch.setattr(Opencodex, "_identity", identity)
    monkeypatch.setattr(Opencodex, "binary", None)
    # The pids here are made up, and on another machine they belong to real processes: none is signalled.
    monkeypatch.setattr(os, "kill", lambda pid, sig: signalled.append((pid, sig)))
    proxy = Opencodex(tmp_path, {"mode": "shared", "port": 0})
    with pytest.raises(OpencodexError, match="ocx start"):  # the user's own proxy is theirs to start
        await proxy.ensure()
    answering[10100] = {"service": "opencodex", "status": "ready", "pid": 1, "version": "2"}
    assert await proxy.ensure() == "http://127.0.0.1:10100"

    proxy.configure({"mode": "standalone", "port": 0})
    assert proxy.environment()["HOME"] == str(tmp_path / "opencodex" / "home")  # it cannot reach the real one
    with pytest.raises(OpencodexError, match="opencodex install"):  # nothing answers, nothing to start
        await proxy.ensure()
    answering[10190] = {"service": "opencodex", "status": "ready", "pid": 77}
    with pytest.raises(OpencodexError, match="另一个 opencodex"):  # not the one in our private home
        await proxy.ensure()
    (proxy.home / ".opencodex").mkdir(parents=True)
    (proxy.home / ".opencodex" / "ocx.pid").write_text("77\n")
    assert await proxy.ensure() == "http://127.0.0.1:10190"
    status = await proxy.status()
    assert not status["ready"] and "模型清单" in status["detail"]  # problems are reported, never raised
    await proxy.close()
    assert signalled == [(77, signal.SIGTERM)]  # ours, left running by an earlier process; never the user's


async def test_our_own_opencodex_has_the_folder_it_needs_to_be_ready(tmp_path, monkeypatch):
    """On a new machine opencodex answered but never counted itself ready: its Codex home was missing."""
    answering: dict[int, dict[str, Any]] = {}
    proxy = Opencodex(tmp_path, {"mode": "standalone", "port": 0})
    codex_home = proxy.home / ".codex"

    async def identity(self: Opencodex, port: int) -> dict[str, Any] | None:
        return answering.get(port)

    async def launch(*command: str, env: dict[str, str], **_: Any) -> Any:
        state = "ready" if codex_home.is_dir() else "failed"  # as opencodex 2.100.27 has it
        assert command[1:3] == ("start", "--port") and env["CODEX_HOME"] == str(codex_home)
        answering[int(command[3])] = {"service": "opencodex", "status": state, "pid": 77}
        return SimpleNamespace(pid=77, returncode=None if state == "ready" else 1)

    monkeypatch.setattr(Opencodex, "binary", "ocx")
    monkeypatch.setattr(Opencodex, "_identity", identity)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.delenv("ADVISOR_DESKTOP_OPENCODEX", raising=False)
    assert await proxy.ensure() == "http://127.0.0.1:10190"
    proxy._process = None  # the pid is made up
    await proxy.close()


def test_opencodex_commands_run_in_the_same_home(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(Opencodex, "binary", "ocx")
    monkeypatch.setattr(os, "execve", lambda program, arguments, env: asked.append((arguments, env)))
    entry.opencodex_command(["login", "codex"], Config("127.0.0.1", 0, tmp_path, "", "", demo=False))
    ((arguments, env),) = asked
    assert arguments == ["ocx", "login", "codex"] and Path(env["CODEX_HOME"]).is_dir()


async def test_the_desktop_app_names_its_own_window_for_a_missing_tool(tmp_path, monkeypatch):
    """Its reader has no terminal and no uv, so nothing missing may be answered with a command to run."""
    answering: dict[int, dict[str, Any]] = {}

    async def identity(self: Opencodex, port: int) -> dict[str, Any] | None:
        return answering.get(port)

    async def models(self: Opencodex) -> list[dict[str, Any]]:
        return [{"id": "m"}]

    monkeypatch.setattr(Opencodex, "_identity", identity)
    monkeypatch.setattr(Opencodex, "models", models)
    monkeypatch.setattr(Opencodex, "binary", None)
    monkeypatch.setattr(llm_module.codexrun, "available", lambda: False)
    monkeypatch.delenv("ADVISOR_DESKTOP_OPENCODEX", raising=False)
    chosen = {"opencodex": {"mode": "standalone", "port": 0, "harness": "codex"}}
    llm = llm_module.LLM(DEFAULTS["llm"] | chosen, tmp_path, desktop=True)
    proxy = llm.opencodex
    status = await proxy.status()
    assert status["desktop"] and not status["installed"] and "点「安装 OpenCodex…」" in status["detail"]

    answering[10190] = {"service": "opencodex", "status": "ready", "pid": 77}
    (proxy.home / ".opencodex").mkdir(parents=True)
    (proxy.home / ".opencodex" / "ocx.pid").write_text("77\n")
    status = await proxy.status()
    assert status["ready"] and not status["codex_sdk"] and "点「安装 Codex CLI…」" in status["detail"]
    with pytest.raises(LLMUnavailable) as refused:
        await OpencodexBackend(proxy, {}, tmp_path / "profile").complete(
            "", "", {}, Job("analysis", "m", "high", False)
        )
    assert str(refused.value) == status["detail"]
    for tool in ("OpenCodex", "Codex CLI"):
        assert "uv " not in proxy.missing(tool)
        assert "uv " in Opencodex(tmp_path, chosen["opencodex"]).missing(tool)  # a server has a terminal
    proxy._adopted = None  # the pid is made up
    await proxy.close()


async def test_a_copy_installed_for_the_dashboard_is_reported_before_it_is_in_use(tmp_path, monkeypatch):
    """The setup guide offers to switch to it. Until the reader does, their own opencodex is the one asked."""
    tool = tmp_path / "tool"
    for file in ("bin/bun", f"node_modules/{PACKAGE}/src/cli/index.ts"):
        (tool / file).parent.mkdir(parents=True, exist_ok=True)
        (tool / file).touch()
    monkeypatch.setattr(Opencodex, "_identity", lambda self, port: asyncio.sleep(0))
    monkeypatch.setattr(Opencodex, "binary", None)
    monkeypatch.setenv("ADVISOR_DESKTOP_OPENCODEX", str(tool))
    proxy = Opencodex(tmp_path, {"mode": "shared", "port": 0}, desktop=True)
    status = await proxy.status()
    assert status["private_runtime"] and not status["installed"] and not status["ready"]
    assert proxy._command() == ()
    proxy.configure({"mode": "standalone", "port": 0})
    assert proxy._command()[0] == str(tool / "bin" / "bun")
    monkeypatch.delenv("ADVISOR_DESKTOP_OPENCODEX")
    proxy.configure({"mode": "shared", "port": 0})
    assert not (await proxy.status())["private_runtime"]
    await proxy.close()


def test_the_desktop_entry_point_marks_its_configuration(tmp_path, monkeypatch):
    started = []
    bound = SimpleNamespace(getsockname=lambda: ("127.0.0.1", 43210), close=lambda: None)
    monkeypatch.setattr(entry, "listening", lambda hosts, port: [bound])
    monkeypatch.setattr(entry, "serve", lambda config, sockets, *, desktop: started.append((config, desktop)))
    config = Config("127.0.0.1", 0, tmp_path, "", "", demo=False)
    entry.listen_and_serve(config)
    entry.listen_and_serve(config, desktop=True)
    assert [(config.desktop, desktop) for config, desktop in started] == [(False, False), (True, True)]


def test_an_older_database_gains_the_archive_column(tmp_path):
    path = tmp_path / "old.sqlite3"
    old = sqlite3.connect(path)
    old.execute(
        "CREATE TABLE background_notes (id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, "
        "created_at TEXT NOT NULL, date TEXT NOT NULL DEFAULT '', kind TEXT NOT NULL, text TEXT NOT NULL, "
        "advisory_id INTEGER)"
    )
    old.execute(
        "INSERT INTO background_notes (symbol, created_at, kind, text) VALUES ('NVDA', 'x', 'fact', 'kept')"
    )
    old.commit()
    old.close()
    store = Store(path)
    assert [note["text"] for note in store.background("NVDA")["notes"]] == ["kept"]
    assert store.archived_background_notes("NVDA") == []
    store.close()
    Store(path).close()  # opening it again changes nothing


@pytest.mark.skipif(os.name == "nt", reason="file modes are POSIX's")
def test_the_database_is_its_owners_alone_to_read(tmp_path):
    # It keeps the credentials entered on the Settings page. The directory made for it, the file and
    # the two files SQLite writes beside it are closed to everybody else, whatever the umask says.
    path = tmp_path / "made-here" / "advisor.sqlite3"
    store = Store(path)
    store.save_settings("broker", {"alpaca_secret_key": "kept to its owner"})
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    written = sorted(file.name for file in path.parent.iterdir())
    assert written == ["advisor.sqlite3", "advisor.sqlite3-shm", "advisor.sqlite3-wal"]
    assert {stat.S_IMODE(file.stat().st_mode) for file in path.parent.iterdir()} == {0o600}
    store.close()
    # One that was open to others - made by an earlier version, or under a loose umask - is closed
    # on the next start; a directory that was already there is left as its owner made it.
    path.chmod(0o644)
    path.parent.chmod(0o755)
    Store(path).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o755


def test_codex_event_stream_yields_the_searches_that_were_run():
    events = "\n".join(
        [
            "not json",
            '{"type":"item.started","item":{"type":"web_search","query":"nvidia q3 results"}}',
            '{"type":"item.completed","item":{"type":"web_search","query":"nvidia q3 results"}}',
            '{"type":"item.completed","item":{"type":"web_search","query":"","action":{"type":"other"}}}',
            '{"type":"item.completed","item":{"type":"web_search","query":"nvidia export rules"}}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"done"}}',
        ]
    )
    assert _codex_searches(events) == ("nvidia q3 results", "nvidia export rules")


async def test_every_channel_posts_a_well_formed_message():
    message = Message("NVDA｜观望", "正文", "http://host/#/stock/NVDA", "urgent", "NVDA")
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"errcode": 0, "ok": True})

    config = {
        **channel_defaults()["telegram"],
        "bot_token": "T",
        "chat_id": "9",
        "device_key": "D",
        "server": "https://push.example",
        "topic": "tp",
        "send_key": "SK",
        "webhook_url": "https://hook.example/x",
    }
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        for key in (k for k in CHANNELS if k != "email"):
            await CHANNELS[key].send(client, config, message)
    bodies = {request.url.host + request.url.path: request.content.decode() for request in sent}
    assert json.loads(bodies["api.telegram.org/botT/sendMessage"])["chat_id"] == "9"
    assert json.loads(bodies["push.example/D"])["level"] == "timeSensitive"
    assert json.loads(bodies["push.example/"])["priority"] == 5
    assert "sctapi.ftqq.com/SK.send" in bodies and len(sent) == len(CHANNELS) - 1
    assert {entry["key"] for entry in describe_channels()} == set(CHANNELS)


async def test_dispatch_reports_missing_fields_and_vendor_errors(monkeypatch):
    config = channel_defaults()
    config["telegram"]["enabled"] = True
    config["wecom"] |= {"enabled": True, "webhook_url": "https://qyapi.example/send?key=1"}
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"errcode": 93000, "errmsg": "invalid key"})
    )
    original = httpx.AsyncClient
    monkeypatch.setattr(
        "advisor.notify.httpx.AsyncClient", lambda **kwargs: original(transport=transport, **kwargs)
    )
    results = await dispatch(config, Message("t", "b", "u"))
    assert results == {"telegram": "未填写：Bot Token、Chat ID", "wecom": "失败：invalid key"}
    assert await dispatch(channel_defaults(), Message("t", "b", "u")) == {}
    assert (utcnow() - timedelta(seconds=1)) < utcnow()


async def test_a_channels_form_and_what_it_lacks_are_said_in_the_readers_language(monkeypatch):
    english = {**wording.table("en"), "邮件": "Email", "SMTP 服务器": "SMTP server", "收件人": "Recipients"}
    english |= {CHANNELS["email"].hint: "Any SMTP mailbox."}
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    config = channel_defaults()
    config["email"]["enabled"] = True  # nothing filled in: nothing is sent

    async def told() -> tuple[str, str, list[str], dict[str, str]]:
        (email,) = [channel for channel in describe_channels() if channel["key"] == "email"]
        labels = [field["label"] for field in email["fields"]]
        return email["label"], email["hint"], labels, await dispatch(config, Message("t", "b", "u"))

    label, hint, labels, missing = await told()
    assert (label, labels[0], missing) == ("邮件", "SMTP 服务器", {"email": "未填写：SMTP 服务器、收件人"})
    assert hint == CHANNELS["email"].hint
    wording.use("en")
    label, hint, labels, missing = await told()
    assert (label, hint, labels[0]) == ("Email", "Any SMTP mailbox.", "SMTP server")
    assert missing == {"email": "Not filled in: SMTP server, Recipients"}


def test_interrupted_research_shares_its_budget_including_the_last_lookup():
    rows = [{"who": "", "what": f"source {n}", "found": str(n) * 5000} for n in range(9)]
    rows.insert(2, {"who": "", "what": "short", "found": "complete fact"})
    rows.append({"who": "advisor", "what": "not a lookup", "found": "not evidence"})
    rows.append({"who": "", "what": "unanswered", "found": ""})
    memo = _gathered(rows)
    assert len(memo) <= 12_000 and "[short]\ncomplete fact" in memo
    assert all(f"[source {n}]\n" + str(n) * 1000 in memo for n in range(9))
    assert memo.count("…") == 9 and "not evidence" not in memo and "unanswered" not in memo


async def test_free_text_preflight_corrects_the_judgment_even_when_the_option_flag_is_off():
    from conftest import analysis

    base = analysis().model_dump()
    calls = []
    old = "立即买一张保护性看跌。"
    new = "40股不足整手，暂不买保护。"
    judgments = iter([old, new])

    class Writer(Backend):
        async def complete(self, system, user, schema, job):
            keys = schema["properties"]
            calls.append((job.task, tuple(keys)))
            if job.task == "draft_check":
                draft = json.loads(user)["draft"]
                assert draft["plan"]["options"]["protection"] == "none"
                issues = [{"part": "judgment", "problem": "持有40股最多可保0张，holders 却说立即买一张。"}]
                body = {"issues": issues if draft["action"]["holders"] == old else []}
            elif "edits" in keys:
                # The one sentence is put right as text; nothing else is written again.
                body = {"edits": [{"path": "action.holders", "text": new}], "rewrite": []}
            elif "entries" in keys:
                body = base["plan"]
            else:
                body = {k: base[k] for k in keys}
                if "action" in keys:
                    body["action"] = body["action"] | {"holders": next(judgments)}
            return Reply(json.dumps(body), tokens=10)

    async def check(draft):
        return {"shares": 40, "protectable_lots": 0}, []

    model = make_llm(Writer("test", []))
    result, receipt = await model.answer(
        Analysis, user="evidence", task="analysis", research=False, draft_check=check
    )
    assert result.action.holders == new and receipt.draft_verified and receipt.tokens == 60
    assert sum("entries" in keys for _, keys in calls) == 1
    assert sum("long_term" in keys for _, keys in calls) == 1
