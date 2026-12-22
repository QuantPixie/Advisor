"""The intraday step and the two blind reviewers answer with the models the reader picks. Local HTTP only."""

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
from advisor.intraday_agents import OUTPUT, SAMPLE, Agents, IntradayError
from advisor.opencodex import catalogue
from advisor.settings import Settings

BASE = "http://127.0.0.1:12345"
ASTRA, FAST = "gpt-6.3-astra", "gpt-6.3-astra--fast"
OPUS, SONNET = "anthropic/claude-opus-5-6", "anthropic/claude-sonnet-5-6"
PAID = "openai-apikey/gpt-6.2-sol"
COMBO = "combo/gpt-6.2-sol"
IDEA = Strategy(steps=[Step(agent="astra", action="plan")])


def rows():
    owners = {ASTRA: "openai", FAST: "openai", OPUS: "anthropic", SONNET: "anthropic", PAID: "openai-apikey"}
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
        assert save("intraday", "gpt-9").status_code == 200  # a model the proxy may list tomorrow
        told = client.post("/api/settings/test-llm", json={"task": "intraday"}).json()
        assert not told["ok"] and "gpt-9" in told["detail"] and asked.await_count == 1


def said(model, text, status="completed"):
    part = {"type": "output_text", "text": json.dumps(text)}
    message = {"type": "message", "role": "assistant", "status": "completed", "content": [part]}
    usage = {"input_tokens": 8, "output_tokens": 2}
    return httpx.Response(200, json={"status": status, "model": model, "output": [message], "usage": usage})


def idea(model=SONNET):
    return said(model, {"action": "take", "reason": "synthetic", "next": "none"})


@pytest.fixture
def wire(store, monkeypatch):
    """A proxy that answers what it is given, and a record of what the Models page is told."""
    fake = FakeLLM()
    fake.told = lambda task: f"prompt for {task}"
    fake.opencodex = SimpleNamespace(
        models=AsyncMock(return_value=rows()), ensure=AsyncMock(return_value=BASE)
    )
    fake.ledger, fake.noted, sent, replies = None, [], [], []
    fake.record = lambda task, **used: fake.noted.append((task, used["model"], used["error"]))

    def respond(request):
        sent.append(json.loads(request.content))
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    client = httpx.AsyncClient
    local = {"transport": httpx.MockTransport(respond)}
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(**kw | local))
    return SimpleNamespace(llm=fake, settings=Settings(store), store=store, sent=sent, replies=replies)


async def test_another_model_or_effort_is_another_policy_and_goes_out_with_every_request(wire):
    agents = Agents(wire)
    usual = await agents.policy(IDEA)
    assert usual["astra"] == FAST

    def pick(model, effort=""):
        wire.settings.update({"llm": {"tasks": {"intraday": {"model": model, "effort": effort}}}})

    pick(FAST, "low")  # what blank stands for: a strategy replayed before stays good
    assert await agents.policy(IDEA) == usual
    pick(FAST, "high")
    assert (await agents.policy(IDEA))["route"] != usual["route"]
    pick(SONNET, "xhigh")
    policy = await agents.policy(IDEA)
    with pytest.raises(IntradayError, match="changed"):
        await agents._astra(SAMPLE, usual)
    wire.replies.append(idea())
    assert (await agents._astra(SAMPLE, policy))["model"] == SONNET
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
