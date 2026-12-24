"""The team: five roles, one table of what sets each to work, and the judges a watched text may be read by.

Rules named here: every model task and Jev use belongs to one role; every trigger of an analysis is in the
table; how far orders go without the reader follows the switches and nothing else; a general model's
yes or no on a watched text stands only with a verbatim sentence from that check's own passages; a
shadow reading is kept and never acted on; and a watch is read by the judge it was signed for, so that
choosing another judge ends it.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from test_event_watch import ADVERSE, ARM, CHECKS, QUOTES, SPEC, primary
from test_service import config, engine, settle  # noqa: F401  (engine is a fixture)

from advisor import event_watch as event
from advisor import team
from advisor.analyst import TRIGGERS as ANALYSIS_TRIGGERS
from advisor.api import create_app
from advisor.engine import Engine
from advisor.event_watch import EventJudgment, EventWatcher
from advisor.jev import USES
from advisor.llm import TASKS
from advisor.util import iso, utcnow

SOURCE = {"source": "sec_filing", "spec": SPEC, "filed_on": "2026-12-09", "published_at": "x", "doc_id": "d1"}
FULL = event.document(primary(QUOTES | {"restatement": ADVERSE}), SPEC)


class Judge:
    """A general model that answers the checks as it is told to."""

    ready = True

    def __init__(self, answers: dict[str, tuple[str, str]]) -> None:
        self.answers, self.calls = answers, []

    async def answer(self, schema, *, task, research, user):
        self.calls.append(task)
        assert schema is EventJudgment and task == "event_judge" and not research
        items = [
            {"id": key, "answer": answer, "quote": quote} for key, (answer, quote) in self.answers.items()
        ]
        return EventJudgment(items=items), SimpleNamespace(model="judge")


def test_every_model_task_and_jev_use_has_one_role_and_every_trigger_is_in_the_table():
    owned = [task for role in team.ROLES.values() for task in role.tasks]
    assert sorted(owned) == sorted(TASKS) and len(owned) == len(set(owned))
    uses = [use for role in team.ROLES.values() for use in role.jev]
    assert sorted(uses) == sorted(USES) and len(uses) == len(set(uses))
    keys = {trigger.key for trigger in team.TRIGGERS}
    assert set(ANALYSIS_TRIGGERS) <= keys and all(trigger.role in team.ROLES for trigger in team.TRIGGERS)
    assert {role for role in team.AREA_ROLE.values()} <= set(team.ROLES)


def test_how_far_orders_go_without_the_reader_follows_the_switches_alone():
    assert team.tier({}) == "remind"
    assert team.tier({"enabled": False, "standing": True, "standing_on_source": True}) == "remind"
    assert team.tier({"enabled": True}) == "remind"
    assert team.tier({"enabled": True, "standing": True}) == "advance"
    assert team.tier({"enabled": True, "standing": True, "standing_on_source": True}) == "agent"
    assert team.tier({"enabled": True, "standing_on_source": True}) == "remind"  # it needs approvals first


async def test_a_general_models_yes_or_no_stands_only_with_a_sentence_from_that_checks_own_passages():
    def watcher(judge: Judge) -> EventWatcher:
        return EventWatcher(object(), None, judge, armed=list, on_result=None)

    signed = event.ballot(ARM)
    honest = Judge({"restatement": ("yes", ADVERSE)})
    outcome, evidence, _, _ = await watcher(honest)._assess(signed, CHECKS, SOURCE, FULL, judge="model")
    assert outcome == "b" and honest.calls == ["event_judge"]
    assert next(row for row in evidence if row["id"] == "restatement")["by"] == "model"

    # A quote that is not in the text, or not in this check's passages, settles nothing.
    for quote in ("We must restate everything we ever filed.", QUOTES["controls"]):
        made_up = Judge({"restatement": ("yes", quote)})
        outcome, evidence, _, _ = await watcher(made_up)._assess(signed, CHECKS, SOURCE, FULL, judge="model")
        assert outcome == "unknown"
        assert next(row for row in evidence if row["id"] == "restatement")["answer"] == "unknown"

    unready = Judge({"restatement": ("yes", ADVERSE)})
    unready.ready = False
    outcome, _, why, _ = await watcher(unready)._assess(signed, CHECKS, SOURCE, FULL, judge="model")
    assert outcome == "unknown" and why == "Model channel unavailable" and not unready.calls
    assert (await watcher(honest)._assess(signed, CHECKS, SOURCE, FULL, judge="oracle"))[0] == "unknown"


async def test_a_shadow_reading_is_kept_and_never_sent_on():
    kept, sent = [], []

    async def on_result(*args: Any) -> None:
        sent.append(args)

    judge = Judge({"restatement": ("yes", ADVERSE)})
    watcher = EventWatcher(
        object(),
        None,
        judge,
        armed=list,
        on_result=on_result,
        shadow=lambda: "model",
        on_shadow=lambda arm, receipt: kept.append((arm["id"], receipt)),
    )
    receipt = SOURCE | {"url": "", "detected_at": ""}
    await watcher._shadow(ARM | {"judge": "jev"}, "model", receipt, FULL)
    assert not sent and len(kept) == 1
    assert kept[0][0] == ARM["id"] and kept[0][1]["judge"] == "model" and kept[0][1]["outcome"] == "b"


def watch_record(event_id: str, spec_key: str, judge: str) -> dict[str, Any]:
    return {
        "symbol": "NVDA",
        "advisory_id": 1,
        "event_id": event_id,
        "account_id": "acct",
        "paper": True,
        "source": "sec_filing",
        "spec": SPEC,
        "spec_key": spec_key,
        "question": "",
        "what": "Quarterly filing",
        "outcomes": ARM["outcomes"],
        "checks": CHECKS,
        "expires_at": iso(utcnow() + timedelta(days=3)),
        "sessions": "regular",
        "fresh_seconds": 120,
        "judge": judge,
    }


async def test_choosing_another_judge_ends_the_watches_signed_for_the_first(engine: Engine):  # noqa: F811
    by_jev = engine.store.add_event_watch(watch_record("e1", "q1", "jev"), {})
    by_model = engine.store.add_event_watch(watch_record("e2", "q2", "model"), {})
    engine.apply_settings({"trading": {"source_judge": "model"}})
    assert engine.store.event_watch(by_jev)["status"] == "void"
    assert engine.store.event_watch(by_model)["status"] == "armed"
    assert engine.store.record_watch_shadow(by_model, {"judge": "jev", "outcome": "a"})
    assert not engine.store.record_watch_shadow(
        by_model, {"judge": "jev", "outcome": "b"}
    )  # the first stands
    assert engine.store.event_watch(by_model)["shadow"]["outcome"] == "a"


async def test_the_quick_brief_words_the_plan_and_names_only_steps_it_has(engine: Engine):  # noqa: F811
    assert await engine.brief("NVDA") is None  # not watched, no plan
    await engine.add_symbol("NVDA")
    await settle(engine, "NVDA", 1)
    engine.llm.calls.clear()
    said = await engine.brief("NVDA")
    assert engine.llm.calls == ["brief"] and said["now"] == "还没到任何价位，等待。"
    assert said["points"] == [
        {"text": "财报超预期，股价高开。", "bears_on": ""}
    ]  # an id the plan lacks is dropped
    view = await engine.team()
    assert [role["key"] for role in view["roles"]] == list(team.ROLES) and view["tier"] == "remind"
    assert "NVDA" in view["desk"]["symbols"] and view["audit"]["analyses"][0]["trigger"] == "initial"


def test_the_team_is_served_and_the_judges_are_checked(tmp_path, monkeypatch):
    async def quiet(_: Engine) -> None:
        """No loops: what the service answers is wanted here."""

    monkeypatch.setattr(Engine, "start", quiet)
    with TestClient(create_app(config(tmp_path))) as client:
        view = client.get("/api/team").json()
        assert {row["key"] for row in view["triggers"]} >= set(ANALYSIS_TRIGGERS) and "trading" in view
        assert client.get("/api/meta").json()["source_judges"].keys() == {"jev", "model"}
        assert client.put("/api/settings", json={"trading": {"source_judge": "oracle"}}).status_code == 400
        assert client.put("/api/settings", json={"trading": {"source_shadow": "oracle"}}).status_code == 400
        assert client.put("/api/settings", json={"trading": {"source_shadow": "model"}}).status_code == 200
        assert client.post("/api/stocks/NVDA/brief").status_code == 404


def test_a_roles_shared_prompt_goes_before_each_of_its_tasks_and_can_be_reworded(tmp_path):
    from advisor.llm import LLM
    from advisor.prompts import SYSTEM, language_note, revised
    from advisor.roles import OWNER, ROLE_PROMPT
    from advisor.settings import DEFAULTS

    llm = LLM(DEFAULTS["llm"], tmp_path)
    told = llm.told("analysis")
    assert told == "\n\n".join(
        (SYSTEM["role_planner"].text, SYSTEM["analyst"].text, language_note("analysis"))
    )
    assert llm.told("event_judge").startswith(SYSTEM["role_trader"].text)
    assert all(OWNER[task] in ROLE_PROMPT for task in TASKS)  # every task has a role that is told something
    llm.instruct({"role_planner": revised("role_planner", "计划专家先说结论。")})
    assert llm.told("gate").startswith("计划专家先说结论。") and llm.told("triage").startswith(
        SYSTEM["role_researcher"].text
    )
    shown = llm.prompts()
    assert shown["analyst"]["before"] == "role_planner" and "深度研判" in shown["role_planner"]["role_tasks"]


def test_a_model_works_in_english_and_writes_for_the_reader_in_their_language(tmp_path):
    from advisor import wording
    from advisor.llm import LLM
    from advisor.prompts import ENGLISH_ONLY, WRITES_IN, language_note, revised
    from advisor.settings import DEFAULTS

    llm = LLM(DEFAULTS["llm"], tmp_path)
    llm.instruct({"analyst": revised("analyst", "只写一句话。")})
    told: dict[str, dict[str, str]] = {}
    for language in wording.LANGUAGES:
        wording.use(language)
        told[language] = {task: llm.told(task) for task in TASKS}
        for task, prompt in told[language].items():
            note = language_note(task)
            assert prompt.endswith("\n\n" + note)
            assert "think, plan and search the web in English" in note
            # Work no page shows is in English throughout; the rest says what the reader reads.
            written = "your whole answer in English" if task in ENGLISH_ONLY else WRITES_IN[language]
            assert written in note, task
        # A reworded prompt is still followed by it, and the Models page says what the model is told.
        assert told[language]["analysis"].endswith("只写一句话。\n\n" + language_note("analysis"))
        assert language_note("analysis") in llm.prompts()["analyst"]["appendix"]
    assert ENGLISH_ONLY < set(TASKS) and all(told["zh"][task] == told["en"][task] for task in ENGLISH_ONLY)
    assert all(told["zh"][task] != told["en"][task] for task in set(TASKS) - ENGLISH_ONLY)
    # What a signature or a cached answer is bound to is the wording alone: another language of the pages
    # changes nothing about what was signed.
    bound = []
    for language in wording.LANGUAGES:
        wording.use(language)
        bound.append({task: llm.told(task, language=False) for task in TASKS})
    assert bound[0] == bound[1]
    assert all("think, plan and search the web" not in text for text in bound[0].values())


def test_a_roles_switches_only_narrow_what_its_tasks_may_do():
    from advisor import roles

    granted = roles.defaults()
    assert roles.may_search(granted, "analysis") and roles.may_consult(granted, "assistant")
    no_research = {"permissions": {"researcher": {"web": False}}}
    # The research before a judgment is the researcher's work: switched off, judgments look nothing up.
    assert not roles.may_search(no_research, "analysis") and not roles.may_search(no_research, "comparison")
    assert roles.may_search(no_research, "assistant")
    planner_off = {"permissions": {"planner": {"web": False, "advisors": False, "jev": False}}}
    assert not roles.may_search(planner_off, "review") and not roles.may_consult(planner_off, "analysis")
    assert roles.may_use_jev(planner_off, "screen") and not roles.may_use_jev(planner_off, "consistency")
    assert roles.allowed(planner_off, "reader", "web")  # a role with no such switch is never narrowed by it
    assert roles.problem({"permissions": {"trader": {"web": False}}})  # the trader has no web to switch
    assert roles.problem({"permissions": {"planner": {"web": "no"}}}) and roles.problem({"models": {}})
    assert roles.problem(planner_off) is None
    assert set(roles.PERMISSIONS) == {key for keys in roles.ROLE_PERMISSIONS.values() for key in keys}


async def test_a_role_switched_off_from_jev_has_its_uses_off(engine: Engine):  # noqa: F811
    engine.settings.update({"jev": {"enabled": True, "api_key": "k"}})
    assert engine.jev.mode("screen") == "on" and engine.jev.mode("event_source") == "on"
    engine.apply_settings({"team": {"permissions": {"researcher": {"web": True, "jev": False}}}})
    assert engine.jev.mode("screen") == "off" and engine.jev.mode("event_source") == "on"
    view = await engine.team()
    researcher = next(role for role in view["roles"] if role["key"] == "researcher")
    assert {row["key"]: row["on"] for row in researcher["permissions"]} == {"web": True, "jev": False}
    assert researcher["prompt"] == "role_researcher"


def test_role_switches_are_checked_where_settings_are_saved(tmp_path, monkeypatch):
    async def quiet(_: Engine) -> None:
        """No loops."""

    monkeypatch.setattr(Engine, "start", quiet)
    with TestClient(create_app(config(tmp_path))) as client:
        bad = client.put("/api/settings", json={"team": {"permissions": {"trader": {"web": False}}}})
        assert bad.status_code == 400
        good = client.put(
            "/api/settings", json={"team": {"permissions": {"lead": {"web": True, "advisors": False}}}}
        )
        assert good.status_code == 200 and good.json()["team"]["permissions"]["lead"]["advisors"] is False


async def test_choosing_another_decision_model_ends_the_watches_signed_for_the_first(engine: Engine):  # noqa: F811
    old = engine.store.add_event_watch(watch_record("e1", "q1", "jev"), {})  # signed before models were named
    luna = engine.store.add_event_watch(
        watch_record("e2", "q2", "jev") | {"decision_model": "openai/gpt-6-luna"}, {}
    )
    engine.apply_settings({"jev": {"provider": "openai", "openai_api_key": "test-openai-key"}})
    assert engine.store.event_watch(old)["status"] == "void"
    assert "决策模型已经换成 openai/gpt-6-luna" in engine.store.event_watch(old)["detail"]
    assert engine.store.event_watch(luna)["status"] == "armed"
    engine.apply_settings({"jev": {"enabled": True}})  # the same model: nothing more ends
    assert engine.store.event_watch(luna)["status"] == "armed"


async def test_a_reading_by_another_decision_model_than_the_one_signed_for_comes_to_nothing():
    class Judge:
        provider, model, model_id = "openai", "gpt-6-luna", "openai/gpt-6-luna"

        def mode(self, use):
            return "on"

        async def ask(self, *args):  # pragma: no cover - must not be reached
            raise AssertionError("asked a model the watch was not signed for")

    watcher = EventWatcher(object(), Judge(), None, armed=list, on_result=lambda *a: None)
    signed = ARM | {"judge": "jev", "decision_model": "typesafe/jev-latest"}
    outcome, evidence, why = await watcher._fast(signed, {}, SOURCE, FULL)
    assert (outcome, evidence) == ("unknown", []) and "another decision model" in why
