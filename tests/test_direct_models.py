"""The intraday step and the two blind reviewers answer with the models the reader picks. Local HTTP only."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from conftest import FakeLLM
from fastapi.testclient import TestClient

from advisor import assistant, llm, model_options, settings, team
from advisor.analytics.intraday import Step, Strategy
from advisor.api import create_app
from advisor.calibration_judges import Judges
from advisor.config import Config
from advisor.intraday_agents import OUTPUT, SAMPLE, Agents, IntradayError, initial_meter
from advisor.opencodex import catalogue
from advisor.settings import Settings

BASE = "http://127.0.0.1:12345"
NEVER = asyncio.Timeout(None)
ASTRA, FAST = "gpt-6.3-astra", "gpt-6.3-astra--fast"
OPUS, SONNET = "anthropic/claude-opus-5-6", "anthropic/claude-sonnet-5-6"
OLDER = "anthropic/claude-opus-4-6"  # takes no effort between high and max
PAID = "openai-apikey/gpt-6.2-sol"
COMBO = "combo/gpt-6.2-sol"
IDEA = Strategy(steps=[Step(agent="astra", action="plan")])


def rows():
    owners = {ASTRA: "openai", FAST: "openai", PAID: "openai-apikey"}
    owners |= dict.fromkeys((OPUS, SONNET, OLDER), "anthropic")
    return catalogue(
        [{"id": name, "owned_by": owner} for name, owner in owners.items()] + [{"id": COMBO}],
        {
            "providerBilling": {"openai": "subscription", "anthropic": "subscription"},
            "combos": [
                {
                    "id": "gpt-6.2-sol",
                    "strategy": "failover",
                    "targets": [
                        {"provider": "openai", "model": "gpt-6.2-sol"},
                        {"provider": "openai-apikey", "model": "gpt-6.2-sol", "metered": True},
                    ],
                }
            ],
        },
    )


def chosen(task="intraday", model="", effort="", second=""):
    return {"tasks": {task: {"model": model, "effort": effort}}, "second_reviewer": second}


def panel(first="", second=""):
    return llm.reviewers(chosen("calibration_judge", first, second=second), rows())


def test_a_blank_seat_takes_a_subscription_of_another_maker_and_a_combo_is_never_taken():
    assert panel() == [ASTRA, OPUS]
    assert panel(SONNET) == [SONNET, ASTRA]  # the second gives way to the first's maker
    assert panel(second=FAST) == [OPUS, FAST]
    assert panel(PAID, SONNET) == [PAID, SONNET]  # by hand, a line paid by use may be taken
    assert panel(COMBO) == ["", OPUS] and panel(second="gpt-9") == [OPUS, ""]
    assert llm.reviewers_problem(OPUS, SONNET) and llm.reviewers_problem("cursor/gpt-6.2-sol", ASTRA)
    assert not llm.reviewers_problem(ASTRA, OPUS)

    assert llm.intraday_model(chosen(), rows()) == FAST
    assert llm.intraday_model(chosen(), [row for row in rows() if row["id"] != FAST]) == ""
    assert llm.intraday_model(chosen(model=PAID), rows()) == PAID
    assert not llm.intraday_model(chosen(model=COMBO), rows())
    assert not llm.intraday_model(chosen(model="gpt-9"), rows())
    for picks_by_itself in ("jev-auto", "cursor/auto", "cursor/auto-balance", "github-copilot/auto"):
        assert llm.direct_problem(picks_by_itself, rows())


def test_a_model_is_known_by_its_own_name_whatever_serves_it():
    for one, other in (
        ("cursor/claude-4.6-opus", "bedrock/us.anthropic.claude-opus-5-6"),
        ("cursor/gpt-5.3-codex", "o4-mini"),
        ("mistral/mistral-large-3", "relay/codestral-2"),
        ("cursor/kimi-k3", "moonshot/moonshot-v1"),
        ("relay/qwen3-max", "relay/qwq-32b"),
        ("cursor/grok-4.7", "xai/grok-4.6--fast"),
    ):
        assert model_options.maker(one) == model_options.maker(other), (one, other)
    makers = [ASTRA, OPUS, "gemini-4-neon", "grok-4.7", "mistral-large-3", "kimi-k3", "qwen3-max", "glm-5.2"]
    assert len(set(map(model_options.maker, makers))) == len(makers)

    names = model_options.answers_to("relay/anthropic/claude-opus-5.6--fast")
    assert {"anthropic/claude-opus-5.6", "claude-opus-5.6", "relay/anthropic/claude-opus-5.6"} < names
    assert not names & {"claude-opus-5", "openai/claude-opus-5.6", "anthropic/claude-sonnet-5.6"}


@pytest.fixture
async def runner(tmp_path, monkeypatch):
    made = llm.LLM(settings.DEFAULTS["llm"], tmp_path)
    monkeypatch.setattr(made.opencodex, "models", AsyncMock(return_value=rows()))
    yield made
    await made.close()


async def test_the_models_page_the_team_and_the_assistant_name_every_model_in_use(runner):
    async def lines(**config):
        runner.configure(settings.DEFAULTS["llm"] | config)
        return {row["task"]: row for row in await runner.plan() if row.get("direct")}

    usual = await lines()
    assert set(usual) == llm.DIRECT_TASKS
    idea, review = usual["intraday"], usual["calibration_judge"]
    assert (idea["model"], idea["effort"], idea["second"], idea["problem"]) == (FAST, "low", None, "")
    assert (review["model"], review["second"]) == (ASTRA, {"model": OPUS, "suggested": OPUS})
    assert llm.assigned(review) == f"{ASTRA}、{OPUS}" and llm.assigned(idea) == FAST
    assert {team.assigned, assistant.assigned} == {llm.assigned}

    tasks = settings.DEFAULTS["llm"]["tasks"]
    picked = await lines(
        tasks=tasks
        | {
            "intraday": {"model": "gpt-9", "effort": "max"},
            "calibration_judge": {"model": SONNET, "effort": "high"},
        }
    )
    assert "gpt-9" in picked["intraday"]["problem"] and not picked["intraday"]["model"]
    review = picked["calibration_judge"]
    assert (review["model"], review["second"]["model"], review["effort"]) == (SONNET, ASTRA, "high")
    assert review["suggested"]["model"] == ASTRA and not review["problem"]


def test_a_pick_is_checked_before_it_is_saved_and_the_test_goes_the_way_the_work_does(tmp_path, monkeypatch):
    app = create_app(Config("127.0.0.1", 0, tmp_path, "", "http://demo.invalid", True))
    engine = app.state.engine
    engine.llm.opencodex._catalog = (time.monotonic(), rows())
    monkeypatch.setattr(engine.llm.opencodex, "models", AsyncMock(return_value=rows()))
    asked = AsyncMock(return_value={"ok": True, "detail": "fine", "model": SONNET, "seconds": 1.0})
    monkeypatch.setattr(engine.intraday.agents, "probe", asked)
    with TestClient(app) as client:

        def save(task="calibration_judge", model="", effort="", **values):
            patch = {"tasks": {task: {"model": model, "effort": effort}}} | values
            return client.put("/api/settings", json={"llm": patch})

        for refused in (
            {"task": "intraday", "model": COMBO},
            {"task": "intraday", "model": "--unsafe"},
            {"model": SONNET, "second_reviewer": OPUS},
            {"second_reviewer": COMBO},
            {"second_reviewer": 5},
            {"fallbacks": {"intraday": OPUS}},
            {"fallbacks": {"calibration_judge": OPUS}},
        ):
            assert save(**refused).status_code == 400, refused
        saved = save(model=SONNET, effort="high", second_reviewer=f" {ASTRA} ").json()["llm"]
        assert saved["tasks"]["calibration_judge"] == {"model": SONNET, "effort": "high"}
        assert saved["second_reviewer"] == ASTRA
        # The other seat is part of the choice, whichever of the two is changed.
        assert save(model=ASTRA).status_code == 400
        assert client.put("/api/settings", json={"llm": {"second_reviewer": OPUS}}).status_code == 400

        assert save("intraday", SONNET).status_code == 200
        told = client.post("/api/settings/test-llm", json={"task": "intraday"}).json()
        assert told["ok"] and told["detail"] == "fine" and asked.await_count == 1
        for unlisted in ("gpt-9", 5):  # a model the proxy may list tomorrow, or nothing of the kind
            assert save("intraday", unlisted).status_code == 200
            told = client.post("/api/settings/test-llm", json={"task": "intraday"}).json()
            assert not told["ok"] and str(unlisted) in told["detail"] and asked.await_count == 1


def said(model, text, status="completed"):
    part = {"type": "output_text", "text": json.dumps(text)}
    message = {"type": "message", "role": "assistant", "status": "completed", "content": [part]}
    usage = {"input_tokens": 8, "output_tokens": 2}
    return httpx.Response(200, json={"status": status, "model": model, "output": [message], "usage": usage})


def idea(model=SONNET):
    return said(model, {"action": "take", "reason": "synthetic", "next": "none"})


@pytest.fixture
def wire(store, monkeypatch):
    """A proxy that answers what it is given, or never, and a record of what the Models page is told."""
    fake = FakeLLM()
    fake.told = lambda task, language=True: f"prompt for {task}"
    fake.opencodex = SimpleNamespace(
        models=AsyncMock(return_value=rows()), ensure=AsyncMock(return_value=BASE)
    )
    fake.ledger, fake.noted, sent, replies = None, [], [], []
    fake.record = lambda task, **used: fake.noted.append((task, used["model"], used["error"]))

    unanswered = asyncio.Event()

    async def respond(request):
        sent.append(json.loads(request.content))
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        if reply is None:
            unanswered.set()
            await asyncio.Event().wait()
        return reply

    client = httpx.AsyncClient
    local = {"transport": httpx.MockTransport(respond)}
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw | local))
    return SimpleNamespace(
        llm=fake, settings=Settings(store), store=store, sent=sent, replies=replies, unanswered=unanswered
    )


async def test_another_model_or_effort_is_another_policy_and_goes_out_with_every_request(wire):
    agents = Agents(wire)
    usual = await agents.policy(IDEA)
    assert usual["astra"] == FAST

    def pick(model, effort=""):
        wire.settings.update({"llm": {"tasks": {"intraday": {"model": model, "effort": effort}}}})

    pick(FAST, "low")  # what blank stands for: a strategy replayed before stays good
    assert await agents.policy(IDEA) == usual
    # Either of the two is enough, and a request already on its way is held to the same.
    for model, effort in ((FAST, "high"), (SONNET, "low")):
        pick(model, effort)
        assert await agents.policy(IDEA) != usual
        with pytest.raises(IntradayError, match="changed"):
            await agents._astra(SAMPLE, usual, NEVER)
    pick("")
    for place, name, moved in (
        (wire.llm.opencodex, "ensure", AsyncMock(return_value="http://127.0.0.1:12346")),
        (wire.llm, "told", lambda task, language=True: "another prompt"),
    ):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(place, name, moved)
            with pytest.raises(IntradayError, match="changed"):
                await agents._astra(SAMPLE, usual, NEVER)
    assert not wire.sent

    pick(SONNET, "xhigh")
    policy = await agents.policy(IDEA)
    wire.replies.append(idea())
    assert (await agents._astra(SAMPLE, policy, NEVER))["model"] == SONNET
    (request,) = wire.sent
    assert (request["model"], request["reasoning"]["effort"]) == (SONNET, "xhigh")
    assert request["max_output_tokens"] == model_options.output_room(OUTPUT, "xhigh") > OUTPUT
    pick("gpt-9")
    with pytest.raises(IntradayError, match="astra_off"):
        await agents.policy(IDEA)


@pytest.mark.parametrize(
    ("reply", "why"),
    [
        (idea(), ""),
        (idea("claude-sonnet-5-6"), ""),  # the provider can be left out of an answer
        (idea(OPUS), "应答的型号不是"),
        (said(SONNET, {"action": "buy"}), "规定格式"),
        (httpx.Response(429, json={"error": "secret"}), "账号和额度"),
        (httpx.ReadTimeout("secret"), "秒内没有答完"),
    ],
)
async def test_the_test_of_an_intraday_model_says_what_would_have_failed_in_a_replay(wire, reply, why):
    wire.settings.update({"llm": {"tasks": {"intraday": {"model": SONNET}}}})
    wire.replies.append(reply)
    told = await Agents(wire).probe()
    assert told["ok"] == (not why) and told["model"] == SONNET and why in told["detail"]
    assert "secret" not in str(told) and len(wire.sent) == 1
    ((task, model, error),) = wire.llm.noted
    assert (task, model) == ("intraday", SONNET) and bool(error) == bool(why)
    (row,) = wire.store.model_receipts("")
    assert row["model"] == SONNET and row["state"] == ("failed" if why else "ok")


async def test_a_harder_effort_sets_more_of_the_budget_aside(wire):
    async def reserved(effort):
        wire.settings.update({"llm": {"tasks": {"intraday": {"model": SONNET, "effort": effort}}}})
        agents, meter = Agents(wire), initial_meter()
        wire.replies.append(idea())
        answer = await agents.call(IDEA, IDEA.steps[0], SAMPLE, await agents.policy(IDEA), meter)
        assert answer["action"] == "take"
        return meter["weighted"]

    usual = await reserved("low")
    assert await reserved("max") - usual == 3 * (model_options.output_room(OUTPUT, "max") - OUTPUT)


@pytest.mark.parametrize("stopped", [False, True])
async def test_a_step_out_of_time_is_told_from_one_that_was_stopped(wire, stopped):
    agents = Agents(wire)
    policy = await agents.policy(IDEA)
    wire.replies.append(None)

    async def step():
        async with asyncio.timeout(None) as limit:

            async def end():
                await wire.unanswered.wait()
                # The step's time can be up right away: it may have waited for the one before it.
                asked.cancel() if stopped else limit.reschedule(0)

            ending = asyncio.create_task(end())
            await agents._astra(SAMPLE, policy, limit)
            await ending

    asked = asyncio.create_task(step())
    with pytest.raises(asyncio.CancelledError if stopped else TimeoutError):
        await asked
    (row,) = wire.store.model_receipts("")
    assert (row["state"], row["model"]) == ("failed", FAST)
    # Being stopped says nothing about the model, so the Models page is not told.
    assert ["没有答完" in error for *_, error in wire.llm.noted] == ([] if stopped else [True])


async def test_the_chosen_reviewers_are_the_ones_shown_priced_and_asked(wire):
    judges, case = Judges(wire.llm, wire.settings, wire.store), {"title": "TEST", "detail": "Report"}
    usual = await judges.preview("research", [case])
    assert usual["models"] == [ASTRA, OPUS] and not usual["metered"]
    pick = {"tasks": {"calibration_judge": {"model": PAID, "effort": "high"}}, "second_reviewer": SONNET}
    wire.settings.update({"llm": pick})
    shown = await judges.preview("research", [case])
    assert shown["models"] == [PAID, SONNET] and shown["metered"] and shown["stamp"] != usual["stamp"]
    assert shown["max_output_tokens"] == 2 * usual["max_output_tokens"]
    assert (await judges.ask(PAID, "research", **case, stamp=usual["stamp"]))["error"] == "changed"
    assert not wire.sent

    verdict = {"verdict": "allow", "reason": "synthetic"}
    wire.replies.extend([said("gpt-6.2-sol", verdict), said(SONNET, verdict | {"extra": 1})])
    told = await judges.probe()
    assert not told["ok"] and SONNET in told["detail"] and PAID not in told["detail"]
    assert {request["model"] for request in wire.sent} == {PAID, SONNET}
    assert all(request["reasoning"]["effort"] == "high" for request in wire.sent)


async def test_a_review_stops_where_the_pair_or_its_billing_is_not_what_was_confirmed(wire):
    judges, case = Judges(wire.llm, wire.settings, wire.store), {"title": "TEST", "detail": "Report"}

    def pick(first="", second="", effort=""):
        task = {"calibration_judge": {"model": first, "effort": effort}}
        wire.settings.update({"llm": {"tasks": task, "second_reviewer": second}})

    usual = await judges.preview("research", [case])
    # One effort for the two: what the second cannot take is not asked of the first either.
    pick(second=OLDER, effort="xhigh")
    shown = await judges.preview("research", [case])
    assert shown["models"] == [ASTRA, OLDER]
    assert shown["max_output_tokens"] == model_options.output_room(usual["max_output_tokens"], "high")

    # Settings refuse two models of one maker. Should they be on file all the same, nobody is asked.
    pick(SONNET, OPUS)
    assert not (await judges.preview("research", [case]))["models"]
    assert (await judges.ask(SONNET, "research", **case, stamp=""))["error"] == "unavailable"

    pick(SONNET, ASTRA)
    shown = await judges.preview("research", [case])
    assert not shown["metered"]
    later = [row | ({"metered": True} if row["id"] == SONNET else {}) for row in rows()]
    wire.llm.opencodex.models.return_value = later
    assert (await judges.ask(SONNET, "research", **case, stamp=shown["stamp"]))["error"] == "changed"
    assert not wire.sent
    shown = await judges.preview("research", [case])
    assert shown["metered"]  # and once that has been shown and confirmed, it is asked
    wire.replies.append(said(SONNET, {"verdict": "allow", "reason": "synthetic"}))
    assert not (await judges.ask(SONNET, "research", **case, stamp=shown["stamp"]))["error"]
