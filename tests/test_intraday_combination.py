"""Fictional signals, isolated dashboard, fake broker. No model calls or external feeds."""

import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient
from test_intraday import DAY, OPEN, SYMBOL, Market, study
from test_intraday_portfolio import install
from test_service import BUY, NO_ANSWER, config, connect, engine, service_app, trading_desk  # noqa: F401

from advisor import api, intraday, portfolio, trading
from advisor.analytics import intraday as rules
from advisor.assistant import Door, Unanswerable
from advisor.intraday_agents import IntradayError


def combination(symbol="DEMO", pool=2500):
    return rules.Combination(
        strategy=study(name="First").strategy,
        parallel=[rules.Strategy(name="Next", symbols=[symbol])],
        start=DAY,
        end=DAY,
        pool_usd=pool,
    )


async def replay(e, spec):
    lab = e.intraday
    key = lab.start((await lab.preview(spec))["token"])["id"]
    await lab.running[key]
    run = e.store.intraday_run(key)
    assert run["state"] == "complete", run["context"]
    return key


@pytest.mark.parametrize(
    "symbol, pool, last",
    [("DEMO", 2500, "closed"), (SYMBOL, 2500, "symbol_taken"), ("DEMO", 1200, "pool_limit")],
)
async def test_one_replay_on_one_clock_and_no_implicit_authority(engine, symbol, pool, last):  # noqa: F811
    await trading_desk(engine, Market())
    spec = combination(symbol, pool)
    answer = engine.store.add_assistant(10, "assistant")
    door = Door(answer, {}, {}, (), [], lambda n: None)
    await engine.assistant.propose_intraday(door, spec.model_dump_json(), "test")
    engine.store.settle_assistant(answer, status="done", text="draft", work={"proposals": door.proposals})
    ident = door.proposals[0]["id"]
    assert engine.assistant.intraday_draft(ident) == spec
    lab = engine.intraday
    result = await engine.assistant.apply(ident)
    key = result["proposals"][0]["run_id"]
    await lab.running[key]
    run = engine.store.intraday_run(key)
    assert run["state"] == "complete", run["context"]
    events = engine.store.intraday_days(key)[0]["context"]["events"]
    assert [(e["member"], e["state"]) for e in events] == [(0, "closed"), (1, last)]
    assert [m["trades"] for m in run["context"]["members"]] == [1, int(last == "closed")]
    assert [m["conflicts"] for m in run["context"]["members"]] == [
        {},
        {} if last == "closed" else {last: 1},
    ]
    assert 0 < run["context"]["peak_invested"] <= run["context"]["peak_reserved"] <= pool
    lines = "".join(lab.fills_csv(key)).splitlines()
    assert lines[0].startswith("strategy,date_et,") and lines[1].startswith("1,")
    assert len(lines) == 2 + (last == "closed")
    assert not engine.store.intraday_tracks()
    with pytest.raises(IntradayError):
        await lab.activate(key)


async def test_skip_route_and_reject_filter_are_different(engine):  # noqa: F811
    await trading_desk(engine, Market())
    route = [dict(metric="move_bp", op="gte", value=1), dict(metric="price", op="lte", value=1)]
    steps = [
        dict(agent="rule", test="conditions", conditions=route[1:], when=dict(match=m, conditions=route))
        for m in ("all", "any")
    ]
    spec = combination()
    spec.strategy.steps = [rules.Step(**steps[0])]
    spec.parallel[0].steps = [rules.Step(**steps[1])]
    key = await replay(engine, spec)
    assert [e["state"] for e in engine.store.intraday_days(key)[0]["context"]["events"]] == [
        "closed",
        "abstain",
    ]


async def prepare(e, monkeypatch, symbol="DEMO"):
    b = Market()
    desk, gate, _ = await trading_desk(e, b)
    e.password_set = lambda: gate.required
    e.settings.update({"trading": {"standing": True}})
    lab = e.intraday
    desk.intraday_present = lab.presence
    desk.intraday_check = lab.last_check
    desk.portfolios = portfolio.Board(e.store, e.config.data_dir, b.at(), clock=b.at)
    desk.portfolio_seal = lab.seal = gate.approval_seal
    desk.track_epoch = lambda: lab.track_generation
    key = await replay(e, combination(symbol))
    for module in (trading, intraday):
        monkeypatch.setattr(module, "utcnow", b.at)
        monkeypatch.setattr(module, "market_day", lambda: DAY)
    b.now = OPEN + 20 * 60
    return b, desk, key


async def sign(desk, key, at, auto=True, revision=0):
    funds = rules.LiveFunds(ticket_usd=575, daily_loss=50, max_shares=at + 1, reserve_usd=700)
    p = await desk.prepare_track(key, at, funds, auto, revision, "session")
    await desk.authorise_track(key, at, p["confirmation"], p["answer"], "session", lambda: True)
    return p["track"]


async def test_two_signed_members_dispatch_once_and_pause_independently(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    a, c = await sign(desk, key, 0), await sign(desk, key, 1)
    lab, store = engine.intraday, engine.store
    assert len(lab.status()["tracks"]) == 2 and not store.intraday_active()
    assert b.account_id not in str(lab.status())
    assert not b.sent
    b.now = OPEN + 30 * 60 + 35
    await engine._intraday_cycle()
    rows = await asyncio.gather(*(desk.arm_from_mandate(k) for k in (a, c)))
    assert all(r and r["state"] == "armed" for r in rows), rows
    assert len(store.intraday_positions()) == 2
    b.now = rows[0]["context"]["due"]
    read = b.account

    async def yield_to_other_worker():
        await asyncio.sleep(0)
        return await read()

    b.account = yield_to_other_worker
    await asyncio.gather(*(desk.advance_intraday(k) for k in (a, c, a, c)))
    assert sorted((r["symbol"], int(r["qty"])) for r in b.sent) == [("DEMO", 2), (SYMBOL, 1)]
    assert all(r["order_class"] == "bracket" for r in b.sent)
    lab.pause_track(a, 1)
    assert store.intraday_busy(a)["state"] == "entry" and store.intraday_mandate(c)
    assert not store.intraday_mandate(a)
    with pytest.raises(trading.TradingRefused):
        await sign(desk, key, 0)
    assert store.intraday_owner(SYMBOL)


async def test_pausing_last_member_cannot_release_an_unacknowledged_buy(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    track = await sign(desk, key, 0)
    other = {"symbol": "DEMO"}
    assert (await desk.prepare(other, BUY))["confirmation"]
    b.now = OPEN + 30 * 60 + 35
    await engine.intraday.scan()
    row = await desk.arm_from_mandate(track)
    b.now = row["context"]["due"]
    b.failure, b.arrives_anyway = NO_ANSWER, True
    await desk.advance_intraday(track)
    engine.intraday.pause_track(track, 1)
    assert not engine.store.intraday_tracks() and engine.store.unresolved_orders(SYMBOL)
    with pytest.raises(trading.TradingRefused) as refused:
        await desk.prepare(other, BUY)
    assert refused.value.status == 409 and len(b.sent) == 1


async def test_same_symbol_rank_and_manual_presence_are_per_member(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch, SYMBOL)
    a, c = await sign(desk, key, 0), await sign(desk, key, 1)
    lab, store = engine.intraday, engine.store
    order = desk.portfolios.priority()
    assert desk.portfolios.rank([c, a, "watch"], order["revision"])
    b.now = OPEN + 30 * 60 + 35
    await lab.scan()
    assert (await desk.arm_from_mandate(a))["state"] == "miss"
    row = await desk.arm_from_mandate(c)
    assert row["state"] == "armed"
    lab.pause_track(c, 1)
    assert store.intraday_live(row["id"])["state"] == "expired"
    b.now = row["context"]["due"]
    await desk.advance_intraday(c)
    assert not b.sent
    assert await sign(desk, key, 1, False) == c
    assert not lab.present(c, "tab", revision=1)
    assert lab.present(c, "tab", revision=2) and not lab.present(a, "tab", revision=1)
    with pytest.raises(IntradayError):
        lab.pause_track(c, 1)
    assert not store.intraday_mandate(c) and store.intraday_mandate(a)


async def test_member_review_cannot_be_transferred_or_resurrected(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    funds = rules.LiveFunds(ticket_usd=575, daily_loss=50, max_shares=1, reserve_usd=700)

    async def preview():
        return await desk.prepare_track(key, 0, funds, True, 0, "first")

    for at, session in ((1, "first"), (0, "other")):
        p = await preview()
        with pytest.raises(trading.TradingRefused):
            await desk.authorise_track(key, at, p["confirmation"], p["answer"], session, lambda: True)
    p = await preview()
    engine.intraday.suspend_tracks()
    with pytest.raises(trading.TradingRefused):
        await desk.authorise_track(key, 0, p["confirmation"], p["answer"], "first", lambda: True)
    assert not engine.store.intraday_tracks() and not b.sent


async def test_low_power_and_restart_expire_unsent_orders(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    a, c = await sign(desk, key, 0), await sign(desk, key, 1)
    b.now = OPEN + 30 * 60 + 35
    await engine.intraday.scan()
    b.power = 970
    first = await desk.arm_from_mandate(a)
    assert first["state"] == "armed"
    assert (await desk.arm_from_mandate(c))["state"] == "miss"  # both fit alone but not together
    engine.store.intraday_recover()
    assert not engine.store.intraday_positions()
    assert engine.store.intraday_mandate(a) and engine.store.intraday_mandate(c)
    b.now = first["context"]["due"]
    assert not await desk.advance_intraday(a) and not b.sent


async def test_parallel_foreground_needs_each_ticket_and_an_unbroken_lease(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    a, c = await sign(desk, key, 0, False), await sign(desk, key, 1, False)
    lab, store = engine.intraday, engine.store
    b.now = OPEN + 30 * 60 + 35
    await lab.scan()
    assert not lab.status()["ideas"]
    for k in (a, c):
        assert lab.present(k, "tab", revision=1)
    await lab.scan()
    ideas = lab.status()["ideas"]
    assert {r["context"]["track"] for r in ideas} == {a, c}
    for row in ideas:
        p = await desk.prepare_intraday(row["id"], 1)
        await desk.authorise_intraday(row["id"], p["confirmation"])
    assert not lab.present(a, "tab", False, 1)
    assert not store.intraday_busy(a) and store.intraday_busy(c)
    b.now = ideas[0]["context"]["due"]
    await desk.advance_intraday(c)
    assert [r["symbol"] for r in b.sent] == ["DEMO"]
    assert (await desk.advance_intraday(c))["state"] == "blocked"
    lab.pause_track(c, 1)
    assert store.intraday_owner("DEMO")
    await desk.advance_intraday(c)
    assert len(b.sent) == 1


def test_combination_api_session_and_scheduler_without_a_tab(tmp_path, monkeypatch):
    b = Market()
    b.now = OPEN + 86400
    for module in (trading, intraday, api):
        monkeypatch.setattr(module, "utcnow", b.at)
    for module in (trading, intraday):
        monkeypatch.setattr(module, "market_day", lambda: DAY)
    app = service_app(config(tmp_path, password="offline-fixture"))
    e = app.state.engine

    async def start():
        connect(e, b)
        e.research.account = await b.account()
        e.settings.update({"trading": {"enabled": True, "standing": True}})
        e._spawn(e._forever("intraday", e._intraday_cycle))

    monkeypatch.setattr(e, "start", start)

    def until(test):
        end = time.monotonic() + 8
        while not test():
            assert time.monotonic() < end, (e.intraday.status(), b.sent)
            time.sleep(0.05)

    root = "/api/intraday"
    with TestClient(app) as client:
        assert client.post("/api/login", json={"password": "offline-fixture"}).status_code == 200
        plan = combination().model_dump(mode="json")
        assert client.post(root + "/validate", json=plan).json() == plan
        preview = client.post(root + "/preview", json=plan).json()
        key = client.post(root + "/runs", json={"token": preview["token"], "confirmed": True}).json()["id"]
        base = f"{root}/runs/{key}"
        until(lambda: e.store.intraday_run(key)["state"] != "running")
        assert client.get(base).json()["context"]["counts"]["closed"] == 2
        assert client.post(base + "/activate", json={"confirmed": True}).status_code == 409
        b.now = OPEN + 20 * 60
        limits = dict(ticket_usd=575, daily_loss=50, max_shares=1, reserve_usd=700)
        for at in range(2):
            path = base + f"/members/{at}"
            response = client.post(path + "/preview", json=dict(funding=limits, automatic=True, revision=0))
            assert response.status_code == 200, response.text
            p = response.json()
            assert "no-store" in response.headers["cache-control"] and p["paper"] and p["member"] == at
            signature = dict(
                answer=p["answer"], confirmed=True, confirmation=p["confirmation"], password="offline-fixture"
            )
            if at == 0:
                assert (
                    client.post(path + "/authorise", json=signature | {"password": "wrong"}).status_code
                    == 403
                )
                assert not e.store.intraday_tracks()
            assert client.post(path + "/authorise", json=signature).status_code == 200
            assert client.post(path + "/authorise", json=signature).status_code == 409
            assert len(e.store.intraday_tracks()) == at + 1 and not b.sent
        assert len(client.get(root).json()["tracks"]) == 2
        assert len([r for r in client.get(root + "/portfolios").json()["strategies"] if r.get("native")]) == 2
        b.now = OPEN + 30 * 60 + 35
        until(lambda: len(e.store.intraday_positions()) == 2)
        b.now = OPEN + 32 * 60
        until(lambda: len(b.sent) == 2)
        assert {r["symbol"] for r in b.sent} == {SYMBOL, "DEMO"}
        assert client.post(path + "/pause", json={"confirmed": True, "revision": 1}).status_code == 200
        assert len(e.store.intraday_tracks()) == 1 and len(e.store.intraday_positions()) == 2


async def test_restart_does_not_pick_up_an_earlier_observation(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    track = await sign(desk, key, 0)
    b.now = OPEN + 30 * 60 + 35
    lab = intraday.Intraday(engine)
    lab.seal = desk.portfolio_seal
    await lab.scan()
    assert lab.observing(track) and not engine.store.intraday_pending_idea(track)
    assert not b.sent


async def test_parallel_grant_rejects_model_members_and_changed_account(engine, monkeypatch):  # noqa: F811
    b, desk, key = await prepare(engine, monkeypatch)
    run = engine.store.intraday_run(key)
    grant = dict(
        track=rules.track_key(key, 1),
        member=1,
        run_id=key,
        automatic=True,
        account_id=b.account_id,
        paper=True,
        revision=1,
        funding=combination().strategy.live_defaults().model_dump(),
    )
    assert rules.track_terms(run, grant)
    # A valid report digest alone cannot grant automation to a strategy with a model step.
    import hashlib

    run["spec"]["parallel"][0]["steps"] = [dict(agent="decision", action="review")]
    info = run["context"]
    info["policy"]["members"][1]["decision"] = "demo"
    info["fingerprint"] = hashlib.sha256(
        json.dumps([run["spec"], info["policy"], "alpaca"], sort_keys=True).encode()
    ).hexdigest()
    assert not rules.track_terms(run, grant)
    assert rules.track_terms(run, grant | dict(automatic=False))
    track = await sign(desk, key, 0)
    b.now = OPEN + 30 * 60 + 35
    await engine.intraday.scan()
    row = await desk.arm_from_mandate(track)
    assert row["state"] == "armed"
    b.account_id = "another-fixture"
    b.now = row["context"]["due"]
    assert (await desk.advance_intraday(track))["state"] == "miss"
    assert not b.sent


async def test_only_an_attached_study_supplies_current_draft_to_the_focused_assistant(engine, monkeypatch):  # noqa: F811
    assistant = engine.assistant
    monkeypatch.setattr(type(assistant), "unready", property(lambda _: ""))
    spec = combination()
    ident = assistant.ask("【日内回测】edit", study=spec)
    async with assistant.session(ident, lambda n: None) as door:
        data = await assistant._lab_material(door)
        assert data["parallel"] and "always" in data["step"]["when"]
        prompt = json.loads(assistant._material(ident, data).split("\n", 1)[1])
        assert prompt["current_draft"] == spec.model_dump(mode="json")
        assert set(door.names) == {"intraday_lab", "propose_intraday"}
    other = assistant.ask("regular", study=spec)
    thread = engine.store.assistant_message(other)["thread"]
    assert "study" not in engine.store.assistant_thread(thread)[-2]["work"]


async def test_ask_by_version_keeps_each_original_member_and_only_replays_matching_rules(engine):  # noqa: F811
    await trading_desk(engine, Market())
    original = combination()
    key = await replay(engine, original)
    a = engine.assistant
    store = engine.store
    for i in range(4):
        store.intraday_create(f"try{i}", study().model_dump(mode="json"), {})
    store.add_assistant(1, "reader", "【日内回测】demo")
    answer = store.add_assistant(1, "assistant")
    async with a.session(answer, lambda _: None) as door:
        lab = await a._lab_material(door)
        assert lab["runs"][4]["members"] == ["First", "Next"]
        first, second = (dict(run_id=key, member=i) for i in (1, 2))
        recipe = dict(strategy=second, parallel=[first], pool_usd=1400)
        await a.propose_intraday(door, json.dumps(recipe), "compare")
        made = door.proposals[-1]
        result = rules.study_from(made["study"])
        assert result.members == original.members[::-1]
        assert result.start == result.end == DAY and result.capital == 1400
        assert made["replay_source"] == "alpaca"
        assert made["recipe"] == recipe
        assert not engine.intraday.running and len(store.intraday_history()) == 5
        changed = second | {"changes": {"max_shares": 1}}
        await a.propose_intraday(door, json.dumps(recipe | {"strategy": changed}), "edit")
        assert door.proposals[-1]["study"]["strategy"]["max_shares"] == 1
        assert "replay_source" not in door.proposals[-1]
        assert rules.study_from(store.intraday_run(key)["spec"]) == original
        for variant in (
            {"execution": "quotes"},
            {"parallel": [first, study().model_dump(mode="json")["strategy"]]},
        ):
            await a.propose_intraday(door, json.dumps(recipe | variant), "changed")
            assert "replay_source" not in door.proposals[-1]
        for bad in (
            {"run_id": key},
            {"run_id": "try2"},
            {"run_id": "unknown"},
            {"run_id": key, "member": 3},
            first | {"member": True},
            first | {"funding": {}},
            first | {"changes": {"authorise": True}},
            first | {"changes": []},
        ):
            with pytest.raises(Unanswerable):
                await a.propose_intraday(door, json.dumps(recipe | {"strategy": bad}), "bad")
        assert not store.intraday_tracks() and not store.intraday_active()


async def test_a_large_lab_keeps_whole_named_strategies_and_can_expand_one_member(engine):  # noqa: F811
    from advisor.assistant import LONGER_ANSWERS

    store, a = engine.store, engine.assistant
    member = study().model_dump(mode="json")["strategy"]
    member["steps"] = [rules.Step(agent="rule", focus="demo" * 60).model_dump(mode="json")] * 8
    for i in range(40):
        members = [member | {"name": f"Example {i} {j} " + "x" * 55} for j in range(8)]
        spec = dict(
            strategy=members[0],
            parallel=members[1:],
            start=str(DAY),
            end=str(DAY),
            execution="bars",
            pool_usd=8000,
        )
        store.intraday_create(f"sample-{i:03}", spec, {"source": "demo"})
    store.add_assistant(2, "reader", "【日内回测】sample-000")
    answer = store.add_assistant(2, "assistant")
    async with a.session(answer, lambda _: None) as door:
        lab = await a._lab_material(door)
        size = len(json.dumps(lab, ensure_ascii=False, separators=(",", ":")))
        assert lab["limited"] and size <= LONGER_ANSWERS["intraday_lab"]
        assert lab["runs"][-1]["id"] == "sample-000"
        assert "spec" not in lab["selected"] and "omitted" in lab["selected"]
        full = await a.intraday_lab(door, "sample-000", member=8)
        assert full["strategy"] == store.intraday_run("sample-000")["spec"]["parallel"][6]
        with pytest.raises(Unanswerable):
            await a.intraday_lab(door, "sample-000", member=True)


async def test_archive_replay_needs_the_catalogue_and_login_and_cannot_apply(engine):  # noqa: F811
    directory, profile, _ = install(engine.config.data_dir)
    profile["groups"].append(profile["groups"][0] | {"code": "next"})
    profile["description"] = {"en": "Untrusted notes", "zh": "Untrusted notes"}
    directory.joinpath("profile.json").write_text(json.dumps(profile))
    store, a = engine.store, engine.assistant

    def ask(text):
        store.add_assistant(1, "reader", text)
        return store.add_assistant(1, "assistant")

    prefix = "【日内回测】【历史策略】"
    for login, text in [(False, prefix), (True, "【日内回测】"), (True, "reader")]:
        engine.password_set = lambda login=login: login
        async with a.session(ask(text + "demo"), lambda _: None) as door:
            assert "archives" not in await a._lab_material(door)
            with pytest.raises(Unanswerable):
                await a.propose_intraday(door, json.dumps(dict(history="primary", groups=["mock"])), "test")
    engine.password_set = lambda: True
    answer = ask(prefix + "replay")
    async with a.session(answer, lambda _: None) as door:
        lab = await a._lab_material(door)
        (item,) = lab["archives"]
        assert set(item) == {"name", "history", "groups", "capital", "start", "end"}
        assert set(item["groups"]) == {"mock", "next"}
        assert all(
            x not in json.dumps(lab) for x in ("Untrusted notes", profile["history"], profile["policy"])
        )
        plan = dict(
            history=item["history"],
            groups=["next", "mock"],
            separate=True,
            compare=[{"model": False}, {"extra": 2}],
        )
        await a.propose_intraday(door, json.dumps(plan), "test")
        (made,) = door.proposals
        assert made["kind"] == "intraday_history" and "study" not in made
        assert made["archive"]["revision"] == profile["history"]
        assert made["archive"]["policy"] == profile["policy"]
        assert made["archive"]["options"] == plan | {
            "capital": 300,
            "start": profile["start"],
            "end": profile["through"],
        }
        for invalid in (
            dict(groups=["next", "next"]),
            dict(groups=["missing"]),
            dict(groups=[]),
            dict(start="2024-01-01"),
            dict(end="2026-01-01"),
            dict(capital=True),
            dict(pause="unknown"),
            dict(locked=1),
            dict(strategy={}),
            dict(compare=[{"live": True}]),
            dict(authorise=True),
            dict(delay=0),
            dict(history="other"),
            dict(priority_run="unknown"),
            dict(compare=[{}]),
            dict(compare=[{"depth": 1}] * 9),
        ):
            with pytest.raises(Unanswerable):
                await a.propose_intraday(door, json.dumps(plan | invalid), "bad")
        fixed = dict(
            strategy=rules.Strategy(max_shares=1).model_dump(mode="json"),
            execution="quotes",
            start=profile["start"],
            end=profile["through"],
        )
        info = dict(
            source="alpaca",
            policy={"version": rules.VERSION},
            total=10,
            processed=10,
            digest="a" * 64,
            fill_policy="sized-exit-1",
        )
        store.intraday_create("example", fixed, info)
        store.intraday_progress("example", info, state="complete")
        live = (await a._lab_material(door))["runs"][0]
        assert live["fixed_share"] and "digest" not in live
        audit = plan | dict(priority_run="example", compare=[])
        await a.propose_intraday(door, json.dumps(audit), "priority")
        history = door.proposals[-1]["archive"]
        assert history["priority"] == {"id": "example", "digest": info["digest"]}
        assert "priority_run" not in history["options"]
        for bad in [dict(capital=500), dict(delay=10), dict(compare=[{"extra": 1}])]:
            with pytest.raises(Unanswerable):
                await a.propose_intraday(door, json.dumps(audit | bad), "bad")
        directory.joinpath("profile.json").write_text(json.dumps(profile | {"policy": "b" * 64}))
        with pytest.raises(Unanswerable):
            await a.propose_intraday(door, json.dumps(plan), "changed")
        store.settle_assistant(answer, status="done", text="draft", work={"proposals": door.proposals})
    assert len(store.intraday_drafts()) == 2
    a.dismiss(door.proposals[1]["id"])
    (saved,) = store.intraday_drafts()
    assert saved["archive"] == made["archive"] and saved["thread"] == 1
    with pytest.raises(ValueError):
        await a.apply(made["id"])
    with pytest.raises(ValueError):
        a.intraday_draft(made["id"])
    assert [r["id"] for r in store.intraday_history()] == ["example"]
    assert not store.intraday_tracks() and not store.intraday_active()
    a.dismiss(made["id"])
    assert not store.intraday_drafts()


async def test_indicative_study_is_distinct_cannot_change_terms_or_follow_a_stale_digest(engine):  # noqa: F811
    from advisor import intraday_archive as archive
    from advisor.intraday_portfolio import MARK_POLICY

    directory, profile, _ = install(engine.config.data_dir)
    group = directory / "strategies" / "example"
    group.mkdir(parents=True)
    extra = profile | {"policy": MARK_POLICY, "history": "d" * 64}
    (group / "profile.json").write_text(json.dumps(extra))
    engine.password_set = lambda: True
    store, assistant = engine.store, engine.assistant
    store.add_assistant(1, "reader", "【日内回测】【历史策略】demo")
    answer = store.add_assistant(1, "assistant")
    async with assistant.session(answer, lambda _: None) as door:
        lab = await assistant._lab_material(door)
        original, marked = lab["archives"]
        assert "basis" not in original and marked["basis"] == "mark"
        plan = dict(history=original["history"], groups=["mock"], benchmark=marked["history"])
        await assistant.propose_intraday(door, json.dumps(plan), "test")
        bound = door.proposals[-1]["archive"]
        assert bound["benchmark"]["revision"] == extra["history"]
        terms = bound["benchmark"]["terms"]
        assert terms == dict(
            start=extra["start"], through=extra["through"], group="mock", capital=300, limit=110, shares=2
        )
        recipe = archive.recipe(bound)
        assert recipe["benchmark"] == marked["history"] and MARK_POLICY not in json.dumps(recipe)
        alone = dict(history=marked["history"], groups=["mock"])
        await assistant.propose_intraday(door, json.dumps(alone), "test")
        assert door.proposals[-1]["archive"]["terms"] == terms
        for bad in (
            plan | dict(compare=[dict(extra=3)]),
            plan | dict(capital=200),
            plan | dict(benchmark=original["history"]),
            plan | dict(priority_run="none"),
            alone | dict(delay=1),
        ):
            with pytest.raises(Unanswerable):
                await assistant.propose_intraday(door, json.dumps(bad), "bad")
        (group / "profile.json").write_text(json.dumps(extra | {"history": "e" * 64}))
        with pytest.raises(Unanswerable):
            await assistant.propose_intraday(door, json.dumps(plan), "changed")
        assert not store.intraday_history() and not store.intraday_tracks() and not store.portfolio_grants()
