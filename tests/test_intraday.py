"""Intraday research, per-plan and recurring consent, and exact broker receipts."""

from __future__ import annotations

import asyncio
import copy
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError
from test_service import NO_ANSWER, Broker, config, engine, service_app, trading_desk  # noqa: F401
from test_sources import http_with

from advisor import intraday, trading
from advisor.analytics import intraday as rules
from advisor.analytics import intraday_fills
from advisor.api import create_app
from advisor.assistant import Door, Unanswerable
from advisor.intraday_agents import Agents, BudgetReached, IntradayError, initial_meter
from advisor.llm import INTRADAY_MODEL
from advisor.sources import SourceError
from advisor.sources.alpaca import Alpaca
from advisor.util import iso

DAY = date(2025, 10, 9)
OPEN = int(datetime(2025, 10, 9, 13, 30, tzinfo=UTC).timestamp())
SYMBOL = "NVDA"


def prices(price=100):
    data = {i: [price, price + 0.1, price - 0.1, price, 50000] for i in range(390)}
    data[0] = [price - 1, price, price - 1, price, 50000]
    return data


def study(**kw):
    return rules.Study(strategy=rules.Strategy(symbols=[SYMBOL], **kw), start=DAY, end=DAY)


def test_completed_window_only_same_bar_stop_first_and_no_fill_at_a_later_low():
    s = study().strategy
    xs = prices()
    signal = rules.candidate(s, 0, 30, {SYMBOL: xs}, {})
    assert signal and signal["price"] == 100
    xs[30] = [150, 999, 1, 2, 1]
    assert rules.candidate(s, 0, 30, {SYMBOL: xs}, {}) == signal
    order = rules.envelope(s, signal, 50)
    assert order and order["hold"] == 30 and order["shares"] == 9
    xs[32] = [101, 103, 99.9, 100, 5000]
    assert rules.fill(s, order, xs, 32)["state"] == "miss"
    xs[32] = [100, 105, 100, 101, 5000]
    xs[33] = [98, 104, 97, 100, 5000]
    result = rules.fill(s, order, xs, 32)
    assert result["reason"] == "stop" and result["sell"] < 98
    assert result["pnl"] < (result["sell"] - result["buy"]) * result["quantity"]
    xs.pop(15)
    assert rules.candidate(s, 0, 30, {SYMBOL: xs}, {}) is None


def test_quotes_cannot_assume_liquidity_or_erase_a_missing_exit_and_idle_days_count():
    s, xs = study().strategy, prices()
    order = rules.envelope(s, {"price": 100}, 5)
    assert order
    book = {"bid": 99.99, "ask": 100.01, "size": 12}
    assert rules.fill(s, order, xs, 32, book={})["state"] == "no_ask"
    assert rules.fill(s, order, xs, 32, book=book | {"size": 1})["state"] == "thin"
    assert rules.fill(s, order, xs, 32, book=book)["state"] == "need_bid"
    assert rules.fill(s, order, xs, 32, book=book, liquidation={})["state"] == "gap"
    assert rules.performance([0, 2, 0, -1], 100)["drawdown_pct"] == 1
    assert rules.performance([0, 2, 0, -1], 100)["days"] == 4
    assert rules.performance([0, 0], 100)["sharpe"] is None
    assert s.schedule(60) == []  # shortened exchange session
    assert rules.envelope(s, {"price": 100}, 30, loss_used=s.daily_loss) is None


@pytest.mark.parametrize(
    "change",
    [
        {"steps": [{"agent": "astra", "action": "confirm"}]},
        {"steps": [{"agent": "decision", "action": "confirm"}] * 2},
        {"steps": [{"agent": "gateway", "action": "submit"}]},
        {"steps": [{"agent": "rule", "action": "plan"}]},
        {"steps": [{"agent": "astra", "when": "news"}]},
        {"signals": [{"minute": 29, "lookback": 30}]},
        {"signals": [{"symbols": ["SPY"]}]},
        {"signals": [{"minute": 370, "hold": 20}]},
        {"signals": [{"require_news": True}]},
        {"steps": [{"agent": "decision"}] * 9},
        {"ticket_usd": float("inf")},
        {"limit_bp": 100},
        {"hold": 61},
        {"delay": 0},
    ],
)
def test_a_template_cannot_relax_the_execution_boundary(change):
    with pytest.raises(ValidationError):
        study(**change)


class Market(Broker):
    @property
    def feeds(self):
        return {"stocks": "sip"}

    power = 50000
    age = 0
    book = "sip"

    def __init__(self):
        super().__init__()
        self.now = OPEN + 30 * 60 + 35
        self.receipts = {}
        self.reads = 0
        self.rows = prices()

    def at(self):
        return datetime.fromtimestamp(self.now, UTC)

    async def account(self):
        return {**await super().account(), "buying_power": self.power}

    async def quotes(self, symbols):
        return {
            sym: dict(
                price=100,
                bid=99.99,
                ask=100.01,
                quote_feed=self.book,
                quote_at=iso(self.at() - timedelta(seconds=self.age)),
                as_of=iso(self.at()),
                ask_size=100,
                bid_size=100,
                quote_regular=True,
            )
            for sym in symbols
        }

    async def intraday_calendar(self, start, end):
        return [(OPEN, OPEN + 390 * 60)]

    async def intraday_minutes(self, names, a, b):
        self.reads += 1
        return {
            name: [[OPEN + i * 60, *r] for i, r in self.rows.items() if a <= OPEN + i * 60 < b]
            for name in names
        }

    async def intraday_receipt(self, key):
        return copy.deepcopy(self.receipts[key])

    def fill(self, qty=2, status="filled"):
        req = self.sent[0]
        shares = int(req["qty"])
        self.shares[SYMBOL] = 40 + qty
        legs = [
            dict(
                id="profit",
                symbol=SYMBOL,
                side="sell",
                type="limit",
                status="new",
                shares=shares,
                filled=0,
                limit_price=float(req["take_profit"]["limit_price"]),
            ),
            dict(
                id="stop",
                symbol=SYMBOL,
                side="sell",
                type="stop",
                status="new",
                shares=shares,
                filled=0,
                stop_price=float(req["stop_loss"]["stop_price"]),
            ),
        ]
        parent = dict(
            id="order-1",
            client_order_id=req["client_order_id"],
            symbol=SYMBOL,
            side="buy",
            type="limit",
            order_class="bracket",
            status=status,
            shares=shares,
            filled=qty,
            average=100,
            filled_at=iso(self.at()),
            limit_price=float(req["limit_price"]),
            legs=legs,
        )
        self.receipts["order-1"] = parent
        return parent


async def setup_day(engine, monkeypatch, **args):  # noqa: F811
    broker = Market()
    desk, _, _ = await trading_desk(engine, broker)
    engine.settings.update({"trading": {"standing": True}})
    lab = engine.intraday
    desk.intraday_present = lab.presence
    desk.intraday_check = lab.last_check
    planned = study(**args)
    key = lab.start((await lab.preview(planned))["token"])["id"]
    await lab.running[key]
    record = engine.store.intraday_run(key)
    assert record["state"] == "complete", record["context"]
    assert not lab.presence() and not broker.sent and not engine.store.intraday_active()
    await lab.activate(key)
    for module in (trading, intraday):
        monkeypatch.setattr(module, "utcnow", broker.at)
        monkeypatch.setattr(module, "market_day", lambda: DAY)
    await lab.scan()
    assert not engine.store.intraday_recent()
    lab.present(key, "tab")
    await lab.scan()
    await lab.scan()
    (row,) = engine.store.intraday_recent()
    assert row["state"] == "idea" and not broker.sent
    simulated = engine.store.intraday_days(key)[0]["context"]["events"][0]
    assert simulated["signal"] == row["context"]["signal"]
    assert simulated["ticket"] == row["context"]["ticket"]
    return broker, desk, row


async def sign(broker, desk, row):
    shown = await desk.prepare_intraday(row["id"], 2)
    assert shown["baseline"] == 40 and shown["paper"] and shown["ticket"]["shares"] == 2
    assert not broker.sent
    repeated = await asyncio.gather(
        *(desk.authorise_intraday(row["id"], shown["confirmation"]) for _ in range(3))
    )
    assert all(x == {"id": row["id"], "state": "armed"} for x in repeated) and not broker.sent
    assert not await desk.advance_intraday()
    broker.now = row["context"]["due"]
    return shown


async def test_only_the_confirmed_lot_is_sold_when_both_exits_are_final(engine, monkeypatch):  # noqa: F811
    broker, desk, row = await setup_day(engine, monkeypatch)
    broker.working = [
        dict(symbol=SYMBOL, side="sell", type="limit", shares=3, filled=0, id="core", limit_price=115)
    ]
    shown = await sign(broker, desk, row)
    assert shown["resting"] == 1
    assert (await desk.advance_intraday())["state"] == "entry"
    assert len(broker.sent) == 1 and broker.sent[0]["order_class"] == "bracket"
    parent = broker.fill()
    assert (await desk.advance_intraday())["state"] == "open"
    await engine.intraday.activate("")  # stops new entries only
    broker.now = row["context"]["until"]
    assert (await desk.advance_intraday())["state"] == "cancel"
    assert broker.cancelled == ["profit"] and len(broker.sent) == 1
    parent["legs"][0]["status"] = "canceled"
    assert not await desk.advance_intraday() and len(broker.sent) == 1
    parent["legs"][1]["status"] = "canceled"
    assert (await desk.advance_intraday())["state"] == "closing"
    assert broker.shares[SYMBOL] == 40 and broker.sent[1]["side"] == "sell"
    exit_id = broker.sent[1]["client_order_id"]
    broker.receipts["order-2"] = dict(
        id="order-2",
        symbol=SYMBOL,
        side="sell",
        type="market",
        shares=2,
        filled=2,
        status="filled",
        client_order_id=exit_id,
        average=101,
        filled_at=iso(broker.at()),
    )
    finished = await desk.advance_intraday()
    assert finished["state"] == "closed" and 1.98 < finished["context"]["pnl"] < 2
    assert not await desk.advance_intraday() and len(broker.sent) == 2
    assert "account_id" not in engine.intraday.status()["live"][0]["context"]


async def test_fill_during_cancellation_never_sends_a_second_exit(engine, monkeypatch):  # noqa: F811
    broker, desk, row = await setup_day(engine, monkeypatch)
    await sign(broker, desk, row)
    await desk.advance_intraday()
    parent = broker.fill()
    broker.now = row["context"]["until"]
    await desk.advance_intraday()
    parent["legs"][0].update(status="filled", filled=2, average=103, filled_at=iso(broker.at()))
    parent["legs"][1].update(status="canceled")
    assert (await desk.advance_intraday())["context"]["reason"] == "target"
    assert len(broker.sent) == 1


async def test_partial_entry_exits_only_one_share_after_the_cancellation_receipts(engine, monkeypatch):  # noqa: F811
    broker, desk, row = await setup_day(engine, monkeypatch)
    await sign(broker, desk, row)
    await desk.advance_intraday()
    parent = broker.fill(1, "partially_filled")
    assert (await desk.advance_intraday())["state"] == "cancel"
    assert broker.cancelled == ["order-1"]
    assert not await desk.advance_intraday()
    parent["status"] = "canceled"
    for leg in parent["legs"]:
        leg["status"] = "canceled"
    assert (await desk.advance_intraday())["state"] == "closing"
    assert int(broker.sent[-1]["qty"]) == 1 and broker.shares[SYMBOL] == 40


@pytest.mark.parametrize(
    "event", ["blur", "power", "quote", "account", "switch", "late", "changed", "pause", "unknown"]
)
async def test_late_or_changed_entries_fail_closed_and_unknown_is_never_resent(engine, monkeypatch, event):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch, reserve_usd=200)
    await sign(b, desk, row)
    if event == "blur":
        engine.intraday.present(row["run_id"], "tab", False)
    if event == "power":
        b.power = 301
    if event == "quote":
        b.age = 8
    if event == "account":
        b.account_id = "different"
    if event == "switch":
        engine.settings.update({"trading": {"standing": False}})
    if event == "late":
        b.now += 10
    if event == "changed":
        b.shares[SYMBOL] += 5
    if event == "pause":
        await engine.intraday.activate("")
    if event == "unknown":
        b.failure, b.arrives_anyway = NO_ANSWER, True
    await desk.advance_intraday()
    await desk.advance_intraday()
    if event == "unknown":
        assert len(b.sent) == 1 and engine.store.intraday_busy()["state"] == "blocked"
        assert engine.store.unresolved_orders(SYMBOL)
    else:
        assert not b.sent and not engine.store.intraday_busy()


async def test_a_changed_core_lot_leaves_the_protection_in_place(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    await sign(b, desk, row)
    await desk.advance_intraday()
    b.fill()
    b.now = row["context"]["until"]
    b.shares[SYMBOL] -= 1
    assert (await desk.advance_intraday())["state"] == "blocked"
    assert not b.cancelled and len(b.sent) == 1


async def test_blocked_watch_summarises_only_its_verified_receipts_and_rechecks(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    await sign(b, desk, row)
    await desk.advance_intraday()
    parent = b.fill()
    b.now = row["context"]["until"]
    b.shares[SYMBOL] -= 1  # external change, never infer an exit from the account balance
    blocked = await desk.advance_intraday()
    assert blocked["state"] == "blocked"
    redacted = engine.intraday.status()["busy"]
    report = desk.intraday_report(redacted)
    assert "买入 2 股、卖出 0 股，差额 2 股" in report
    assert "止盈单尚未结束" in report and "止损单尚未结束" in report
    assert "order-1" not in report and "profit" not in report
    assert "无法确认余股" in desk.intraday_report(redacted | {"id": "different"})
    b.now += 36
    assert "无法确认余股" in desk.intraday_report(redacted)
    parent["legs"][0].update(status="partially_filled", filled=1, average=101)
    parent["legs"][1].update(shares=1)
    assert not await desk.advance_intraday()
    assert "买入 2 股、卖出 1 股，差额 1 股" in desk.intraday_report(redacted)
    parent["legs"][0]["replaced_by"] = "unknown"
    assert not await desk.advance_intraday()
    assert "无法确认余股" in desk.intraday_report(redacted)
    assert engine.store.intraday_busy() == blocked
    assert not b.cancelled and len(b.sent) == 1


async def test_incomplete_receipts_are_shown_before_takeover_without_disclosing_account_ids(tmp_path):
    app = create_app(config(tmp_path))
    store = app.state.engine.store
    store.intraday_create("demo", study().model_dump(mode="json"), {})
    store.intraday_progress("demo", {}, "complete")
    assert store.intraday_add(
        dict(
            id="example",
            run_id="demo",
            day=str(DAY),
            symbol=SYMBOL,
            state="blocked",
            context={"account_id": "hidden"},
        )
    )
    assert store.open_order(
        dict(symbol=SYMBOL, client_order_id="demo-order", account_id="hidden", paper=True, request={})
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://advisor.test/api"
    ) as client:
        data = await client.get("intraday")
        row = data.json()["busy"]
        assert row["awaiting_receipt"] and "无法确认余股" in row["receipt_summary"]
        assert "account_id" not in row["context"] and "hidden" not in row["receipt_summary"]
        assert (
            await client.post("intraday/trades/example/takeover", json={"confirmed": True})
        ).status_code == 409
        assert store.intraday_busy()["state"] == "blocked"
        assert len(store.unresolved_orders()) == 1
    await app.state.engine.stop()


async def test_submitting_a_run_is_explicit_and_consumes_the_preview_once(tmp_path):
    app = create_app(config(tmp_path))
    lab = app.state.engine.intraday
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://advisor.test/api"
    ) as client:
        start = (await client.get("intraday")).json()
        assert start["active"] is None and start["decision"] == "off"
        spec = study().model_dump(mode="json")
        assert (await client.post("intraday/validate", json=spec)).json() == spec
        assert (await client.post("intraday/preview", json=spec | {"submit": True})).status_code == 422
        token = (await client.post("intraday/preview", json=spec)).json()["token"]
        for value in (1, "true", False):
            assert (
                await client.post("intraday/runs", json=dict(token=token, confirmed=value))
            ).status_code == 422
        post = dict(confirmed=True, token=token)
        key = (await client.post("intraday/runs", json=post)).json()["id"]
        if key in lab.running:
            await lab.running[key]
        result = (await client.get("intraday/runs/" + key)).json()
        assert result["state"] == "complete" and len(result["curve"]) == len(result["days"]) == 1
        csv_file = await client.get(f"intraday/runs/{key}/fills.csv")
        assert csv_file.status_code == 200 and csv_file.text.startswith("date_et,window,symbol")
        assert "attachment" in csv_file.headers["content-disposition"]
        assert (await client.get("intraday/runs/other/fills.csv")).status_code == 409
        assert (await client.post("intraday/runs", json=post)).status_code == 409
        assert (await client.post("intraday/runs/" + key + "/activate", json={})).status_code == 422
        assert (
            await client.post("intraday/runs/" + key + "/activate", json={"confirmed": True})
        ).status_code == 200
        assert not lab.presence()
        assert (await client.post("intraday/presence/" + key)).json()["watching"]
        # A tab on an old run must not see another tab's current lease as its own.
        assert not (await client.post("intraday/presence/previous")).json()["watching"]
        assert lab.presence()
        assert (await client.post("intraday/pause")).status_code == 200
        assert not lab.presence() and lab.store.intraday_active() is None
        assert not lab.store.intraday_busy()
    await app.state.engine.stop()


async def test_assistant_can_only_propose_and_the_reader_starts_the_completed_draft(engine):  # noqa: F811
    assist = engine.assistant
    store = engine.store
    answer = store.add_assistant(10, "assistant")
    door = Door(answer, {}, {}, (), [], lambda n: None)
    assert set((await assist.intraday_lab(door))["presets"]) == {"rules", "decision", "astra", "together"}
    with pytest.raises(Unanswerable):
        await assist.propose_intraday(door, '{"activate":true}', "bad")
    await assist.propose_intraday(door, study().model_dump_json(), "test only")
    store.settle_assistant(answer, status="done", text="draft", work={"proposals": door.proposals})
    key = door.proposals[0]["id"]
    assert not store.intraday_history() and assist.intraday_draft(key) == study()
    result = await assist.apply(key)
    run = result["proposals"][0]["run_id"]
    await engine.intraday.running[run]
    assert store.intraday_run(run)["state"] == "complete"
    assert not store.intraday_active() and not store.intraday_busy()
    store.add_assistant(10, "reader", f"[Intraday backtest] please review {run}")
    follow = store.add_assistant(10, "assistant")
    async with assist.session(follow, lambda n: None) as lab:
        data = await assist._lab_material(lab)
        assert data["selected"]["id"] == run and data["selected"]["spec"] == study().model_dump(mode="json")
        assert "metrics" not in data["runs"][0]
    with pytest.raises(ValueError):
        await assist.apply(key)


async def test_replay_reuses_observed_versions_and_never_todays_tags_or_a_later_revision(engine, monkeypatch):  # noqa: F811
    import advisor.store as st

    s = study(news_minutes=60).strategy
    now = datetime.fromtimestamp(OPEN, UTC)
    monkeypatch.setattr(st, "utcnow", lambda: now)
    event = dict(
        uid="event",
        source="alpaca",
        published_at=iso(now),
        symbols=[SYMBOL],
        title="Nvidia announces new $10 billion chip contract",
    )
    engine.store.add_news(event)
    engine.store.add_news(event | {"uid": "copy"})
    now += timedelta(minutes=4)
    engine.store.add_news(event | {"symbols": ["DIA"], "title": "Nvidia cancels the contract for chips"})
    engine.store.add_news(event | {"uid": "future", "published_at": iso(now + timedelta(hours=5))})
    assert intraday.headlines(engine.store, s, OPEN - 1) == {}
    first = intraday.headlines(engine.store, s, OPEN + 30)
    assert len(first[SYMBOL]) == 1 and first[SYMBOL][0]["headline"] == event["title"]
    assert not intraday.headlines(engine.store, s.model_copy(update={"symbols": ["DIA"]}), OPEN + 30)
    assert intraday.headlines(engine.store, s, OPEN + 7200) == {}


def test_replay_duplicates_are_decided_again_at_each_observation():
    strategy = study(news_minutes=30, include_rtpr=True).strategy
    title = "Sample firm announces new quarterly results"

    def item(seconds, **fields):
        at = intraday.stamp(OPEN + seconds)
        return (
            dict(title=title, revision="initial", received_at=at, published_at=at, symbols=[SYMBOL]) | fields
        )

    versions = [
        item(-12 * 3600 - 1800),  # prevents a retelling only up to and including the open
        item(-30, title=title + " today"),
        item(-25, title=title + " today"),
        item(0, revision="update", source="rtpr"),
        item(1, title="Independent delivery forecast", published_at=intraday.stamp(OPEN + 3)),
    ]
    cuts = [OPEN, OPEN + 1, OPEN + 1, OPEN + 3]
    news = intraday._SessionNews(strategy, versions, cuts)
    assert news.at(OPEN) == {}
    assert news.at(OPEN + 1)[SYMBOL] == [
        {"headline": title, "age_sec": 0, "revision": "update"},
        {"headline": title + " today", "age_sec": 31, "revision": "initial"},
    ]
    assert news.at(OPEN + 3)[SYMBOL][0]["headline"] == "Independent delivery forecast"
    for cut in reversed(cuts):
        assert news.at(cut) == intraday.headlines(None, strategy, cut, versions)
    assert not intraday.headlines(None, strategy, OPEN, [])


async def test_old_news_watches_keep_their_scope_when_rtpr_starts(engine, monkeypatch):  # noqa: F811
    now = datetime.fromtimestamp(OPEN, UTC)
    monkeypatch.setattr("advisor.store.utcnow", lambda: now)
    engine.store.add_news(
        dict(
            uid="rtpr:example",
            source="rtpr",
            published_at=iso(now),
            symbols=[SYMBOL],
            title="Example announces clinical trial results " + "and updated details " * 12 + "approval",
        )
    )
    old = study(news_minutes=30, signals=[{"require_news": True}]).strategy
    assert not intraday.headlines(engine.store, old, OPEN + 1)
    signed = old.model_copy(update={"include_rtpr": True})
    assert not intraday.headlines(engine.store, signed, OPEN)
    rows = intraday.headlines(engine.store, signed, OPEN + 1)[SYMBOL]
    assert rows[0]["age_sec"] == 0
    (excerpt,) = rules.Signal(news_pattern="approval").headlines(rows)
    assert len(excerpt["headline"]) == 220
    engine.store.add_news(
        dict(
            uid="other",
            source="alpaca",
            published_at=iso(now),
            symbols=[SYMBOL],
            title="Example acquires factory",
        )
    )
    rows = intraday.headlines(engine.store, signed, OPEN + 300)[SYMBOL]
    assert [r["age_sec"] for r in rows] == [299, 300]
    now += timedelta(minutes=2)
    engine.store.link_news_symbols("rtpr:example", ["DIA"])
    second = signed.model_copy(update={"symbols": ["DIA"]})
    assert not intraday.headlines(engine.store, second, OPEN + 120)
    assert intraday.headlines(engine.store, second, OPEN + 121)["DIA"][0]["age_sec"] == 0
    assert not intraday.headlines(engine.store, old.model_copy(update={"symbols": ["DIA"]}), OPEN + 121)
    with pytest.raises(ValidationError):
        study(include_rtpr=True, news_minutes=0)


async def test_rtpr_watch_stops_on_source_loss_without_affecting_other_watches(engine):  # noqa: F811
    lab = engine.intraday
    for key, wire in (("classic", False), ("wire", True)):
        spec = study(news_minutes=30, signals=[{"require_news": True}], include_rtpr=wire)
        engine.store.intraday_create(key, spec.model_dump(mode="json"), {})
        engine.store.intraday_progress(key, {}, "complete")
        engine.store.intraday_activate(key, spec.strategy.live_defaults().model_dump())
        assert lab.feeds_ready(engine.store.intraday_active()) is not wire
        lab.wire_changed()
        assert bool(engine.store.intraday_active()) is not wire
    with pytest.raises(IntradayError, match="changed"):
        await lab.activate("wire")


async def test_agent_pipeline_halts_on_weak_evidence_charges_once_and_enforces_limits(engine, monkeypatch):  # noqa: F811
    from advisor.decision_wire import Choice

    agents = Agents(engine)
    s = study(steps=rules.PRESETS["together"], decisions=1, astras=1).strategy
    c = rules.candidate(s, 0, 30, {SYMBOL: prices()}, {})
    with pytest.raises(IntradayError, match="decision_off"):
        await agents.policy(s)
    model = "liquid/d1.3-ultra"
    calls = []

    async def ask(state, question, historical):
        calls.append("decision")
        assert historical and "symbol" not in state["observed"] and "price" not in state["observed"]
        assert "closed" not in state
        return SimpleNamespace(tokens=52, model=model, answers={"verdict": Choice("take", 0.99, 0.93, {})})

    async def reply(state, policy, limit):
        calls.append("astra")
        assert state["prior"][0]["action"] == "take"
        return dict(action="quick", model=INTRADAY_MODEL, tokens=100, reason="test", next="test")

    async def policy(s):
        return dict(version=rules.VERSION, decision=model, astra=INTRADAY_MODEL, prompt="a", route="b")

    engine.jev = SimpleNamespace(model_id=model, intraday=ask)
    engine.llm.told = lambda task, language=True: "prompt"
    monkeypatch.setattr(agents, "policy", policy)
    monkeypatch.setattr(agents, "_astra", reply)
    p = await policy(s)
    meter = initial_meter()
    plan = await agents.evaluate(s, c, p, meter)
    assert plan["hold"] == 15 and calls == ["decision", "astra"]
    assert meter["weighted"] >= 352 and meter["tokens"] == 152
    assert await agents.evaluate(s, c, p, meter) == plan
    assert meter["hits"] == 2 and len(calls) == 2
    with pytest.raises(BudgetReached):
        await agents.evaluate(s, c | {"move_bp": 50}, p, meter)
    with pytest.raises(BudgetReached):
        await agents.evaluate(
            s.model_copy(update={"weighted_tokens": 5}), c | {"move_bp": 51}, p, initial_meter()
        )

    async def low(*args, **kw):
        return SimpleNamespace(tokens=1, model=model, answers={"verdict": Choice("take", 0.99, 0.5, {})})

    engine.jev.intraday = low
    blocked = await agents.evaluate(s, c | {"move_bp": 49}, p, initial_meter())
    assert (
        not blocked["eligible"] and blocked["trace"][0]["action"] == "unclear" and calls.count("astra") == 1
    )


async def test_malformed_and_missing_bracket_receipts_never_suggest_a_sale(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    await sign(b, desk, row)
    await desk.advance_intraday()
    parent = b.fill()
    signed = engine.store.intraday_live(row["id"])
    for bad in (
        {"legs": []},
        {"symbol": "AAPL"},
        {"filled": 4},
        {"client_order_id": "other"},
        {"replaced_by": "another"},
    ):
        with pytest.raises(ValueError):
            intraday_fills.reconcile(signed, parent | bad)
    parent["legs"][0].update(status="filled", filled=2, average=105)
    parent["legs"][1].update(status="filled", filled=2, average=94)
    assert (await desk.advance_intraday())["state"] == "blocked"
    assert not b.cancelled and len(b.sent) == 1


async def test_alpaca_replay_reads_sip_without_fallback_and_receipts_keep_nested_legs():
    calls = []

    def handle(req):
        assert req.method == "GET"
        calls.append(req.url.path)
        q = dict(req.url.params)
        if req.url.path == "/v2/stocks/bars":
            assert q["feed"] == "sip" and q["asof"] == "-" and q["adjustment"] == "raw"
            next_page = "page_token" not in q
            return httpx.Response(
                200,
                json={
                    "bars": {
                        SYMBOL: [
                            dict(
                                t=intraday.stamp(OPEN + (0 if next_page else 60)),
                                o=100,
                                h=101,
                                l=98,
                                c=99,
                                v=1,
                            )
                        ]
                    },
                    "next_page_token": "x" if next_page else None,
                },
            )
        if req.url.path == "/v2/stocks/quotes":
            return httpx.Response(
                200,
                json={
                    "quotes": {
                        SYMBOL: [
                            {
                                "t": intraday.stamp(OPEN + 2),
                                "bp": 100,
                                "ap": 100.01,
                                "as": 1,
                                "bs": 2,
                                "c": ["R"],
                            }
                        ]
                    }
                },
            )
        if req.url.path == "/v2/calendar":
            return httpx.Response(200, json=[{"date": str(DAY), "open": "09:30", "close": "13:00"}])
        assert req.url.path == "/v2/orders/myid" and q["nested"] == "true"
        return httpx.Response(
            200,
            json={
                "id": "myid",
                "filled_qty": "2",
                "filled_avg_price": "102.12",
                "legs": [{"id": "leg", "filled_qty": "0"}],
            },
        )

    http = http_with(handle)
    alpaca = Alpaca(http, "PK123", "secret")
    try:
        assert await alpaca.intraday_calendar(DAY, DAY) == [(OPEN, OPEN + 210 * 60)]
        assert len((await alpaca.intraday_minutes([SYMBOL], OPEN, OPEN + 120))[SYMBOL]) == 2
        assert (await alpaca.intraday_quote(SYMBOL, OPEN))["size"] == 100
        receipt = await alpaca.intraday_receipt("myid")
        assert receipt["average"] == 102.12 and receipt["legs"][0]["id"] == "leg"
        with pytest.raises(SourceError):
            await alpaca.intraday_receipt("./bad")
    finally:
        await http.close()


def test_a_new_story_can_trigger_on_flat_prices_but_is_not_billed_again_each_minute():
    s = study(
        news_minutes=15,
        signals=[
            dict(minute=30, until=60, interval=1, rank="news", direction="either", threshold_bp=0, lookback=5)
        ],
    ).strategy
    bars = {SYMBOL: prices()}
    story = {SYMBOL: [{"age_sec": 12, "headline": "A first report"}]}
    assert not rules.candidate(s, 0, 30, bars, {})
    c = rules.candidate(s, 0, 30, bars, story)
    assert c["move_bp"] == 0
    story[SYMBOL][0]["age_sec"] += 60
    assert not rules.candidate(s, 0, 31, bars, story)
    with pytest.raises(ValidationError):
        study(signals=[{"rank": "news"}])


def test_incomplete_reference_window_cannot_inflate_a_turnover_spike():
    s = study(signals=[dict(confirm="activity")]).strategy
    bars = prices()
    del bars[1]
    prior = rules.prior_day(s, {SYMBOL: bars}, 390)
    assert prior[SYMBOL][(30, 30)] is None
    assert not rules.candidate(s, 0, 30, {SYMBOL: prices()}, {}, [prior] * 15)


def test_block_interval_keeps_idle_days_and_declines_tiny_samples():
    daily = [-2, -1, 1, 6, 0, 0, 0] * 40
    assert not rules.uncertainty(daily[:30])
    interval = rules.uncertainty(daily)
    estimate = rules.performance(daily, 10000)["sharpe"]
    assert interval[0] < estimate < interval[1]
    assert interval == rules.uncertainty(daily)


@pytest.mark.parametrize("conflict", ["bid", "crossing", "wrong_feed", "thin", "nonfirm", "short"])
async def test_conflicting_orders_and_non_executable_books_do_not_hide_ideas_or_touch_core_orders(
    engine,  # noqa: F811
    monkeypatch,
    conflict,
):
    b, desk, row = await setup_day(engine, monkeypatch)
    if conflict in ("bid", "crossing"):
        b.working = [
            dict(
                symbol=SYMBOL,
                side="buy" if conflict == "bid" else "sell",
                type="limit",
                shares=1,
                filled=0,
                id="core",
                limit_price=99,
            )
        ]
    elif conflict == "short":
        b.shares[SYMBOL] = -2
    else:
        q = await b.quotes([SYMBOL])
        q[SYMBOL].update(
            {
                "wrong_feed": dict(quote_feed="iex"),
                "thin": dict(ask_size=1),
                "nonfirm": dict(quote_regular=False),
            }[conflict]
        )

        async def quotes(names):
            return q

        monkeypatch.setattr(b, "quotes", quotes)
    with pytest.raises(trading.TradingRefused):
        await desk.prepare_intraday(row["id"], 2)
    assert not b.sent and not b.cancelled and not b.replaced
    assert engine.store.intraday_live(row["id"])["state"] == "idea"


async def test_a_changed_exit_id_cannot_be_cancelled_or_counted_against_the_position(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    await sign(b, desk, row)
    await desk.advance_intraday()
    parent = b.fill()
    assert (await desk.advance_intraday())["state"] == "open"
    parent["legs"][0]["id"] = "foreign"
    b.now = row["context"]["until"]
    assert (await desk.advance_intraday())["state"] == "blocked"
    assert not b.cancelled and len(b.sent) == 1


async def test_another_sale_must_leave_the_incremental_lot_and_existing_orders_alone(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    b.working = [
        dict(symbol=SYMBOL, side="sell", type="limit", shares=3, filled=0, id="core", limit_price=115)
    ]
    await sign(b, desk, row)
    await desk.advance_intraday()
    b.fill()
    await desk.advance_intraday()
    snap = await desk._account_now(SYMBOL)
    sale = {"side": "sell", "type": "market", "shares": 38, "time_in_force": "day"}
    with pytest.raises(trading.TradingRefused):
        desk._check(SYMBOL, sale, snap)
    assert desk._check(SYMBOL, sale | {"shares": 37}, snap)["qty"] in ("37", 37)
    assert len(b.sent) == 1 and not b.cancelled


async def test_a_final_veto_can_only_stop_the_signed_order(engine, monkeypatch):  # noqa: F811
    lab = engine.intraday
    votes = []

    async def policy(s):
        return {"version": rules.VERSION, "decision": "test"}

    async def gate(s, c, plan, policy, meter, day=""):
        votes.append(day)
        return {"action": "pass" if day else "take", "ms": 5, "agent": "decision"}

    monkeypatch.setattr(lab.agents, "policy", policy)
    monkeypatch.setattr(lab.agents, "gate", gate)
    b, desk, row = await setup_day(engine, monkeypatch, steps=[{"agent": "decision", "action": "confirm"}])
    await sign(b, desk, row)
    end = await desk.advance_intraday()
    assert end["state"] == "miss" and end["context"]["final_vote"]["action"] == "pass"
    assert votes == ["", row["day"]] and not b.sent


async def test_a_focused_draft_cannot_call_account_tools_even_with_interleaved_threads(engine):  # noqa: F811
    import json

    from test_core import Backend, make_llm

    from advisor.assistant import Answer

    e = engine
    backend = Backend("writer", ['{"text":"draft","follow_ups":[]}'] * 2)
    backend.can_use_tools = True
    llm = make_llm(backend)
    e.store.add_assistant(3, "reader", "【日内回测】test")
    e.store.add_assistant(6, "reader", "regular")
    a = e.store.add_assistant(3, "assistant")
    b = e.store.add_assistant(6, "assistant")
    async with e.assistant.session(a, lambda n: None) as day:
        assert set(day.names) == {"intraday_lab", "propose_intraday"}
        assert (await e.assistant._called(day, "account", {}))[1]
        assert not day.calls
        lab = await e.assistant._lab_material(day)
        text = e.assistant._material(a, lab)
        shown = json.loads(text.split("\n", 1)[1])
        assert day.calls == 1 and shown["intraday_lab"]["defaults"]["astras"] == 2
        assert set(shown["dashboard"]) == {"prices"}
        await llm.answer(Answer, user=text, task="assistant", tools=day)
        assert not backend.jobs[-1].research and not backend.jobs[-1].counsel
    async with e.assistant.session(b, lambda n: None) as chat:
        assert len(chat.names) > 2 and "intraday_lab" in chat.names
        await llm.answer(Answer, user=e.assistant._material(b), task="assistant", tools=chat)
        assert backend.jobs[-1].research and backend.jobs[-1].counsel
    await llm.close()


async def test_expired_presence_invalidates_authorisation_even_on_reconnecting(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    await sign(b, desk, row)
    engine.intraday._here = 1
    engine.intraday.present(row["run_id"], "tab")
    assert engine.store.intraday_live(row["id"])["state"] == "expired"
    assert not await desk.advance_intraday() and not b.sent


async def test_one_share_cap_is_the_same_in_the_replay_and_the_confirmed_plan(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch, max_shares=1)
    assert row["context"]["ticket"]["shares"] == 1
    with pytest.raises(trading.TradingRefused):
        await desk.prepare_intraday(row["id"], 2)
    shown = await desk.prepare_intraday(row["id"], 1)
    assert shown["ticket"]["shares"] == 1 and not b.sent


def test_matched_runs_do_not_mix_dates_costs_tapes_or_duplicate_workflows():
    from advisor.analytics.intraday_comparison import comparable

    info = dict(
        policy={"version": "a"}, source="simulation", tape="b", counts={}, metrics={}, tail={}, usage={}
    )

    def record(key, steps=None, **edits):
        spec = study(name=str(key), steps=steps or [], **edits).model_dump(mode="json")
        return dict(id=key, state="complete", spec=spec, context=info)

    a = record(1)
    b = record(2, rules.PRESETS["decision"])
    rows = comparable(
        a,
        [
            a,
            b,
            record(3),
            record(4, slippage_bp=3),
            record(5, max_shares=1),
            record(6) | {"state": "capped"},
            record(7) | {"context": info | {"tape": "d"}},
            record(8, rules.PRESETS["astra"]) | {"context": info | {"fill_policy": "sized-exit-1"}},
        ],
    )
    assert [r["id"] for r in rows] == [1, 2]
    assert not comparable(a, [a, record(2)])
    assert len(comparable(a, [record(9, rules.PRESETS["decision"], reserve_usd=2000)])) == 2


def test_complementary_folds_detect_reversed_rank_without_rewarding_duplicate_runs():
    from advisor.analytics.intraday_comparison import selection_risk

    opposite = [
        [(-1) ** j * (i + 1) + (-1) ** (j // 20) * beta for j in range(200)]
        for i, beta in enumerate((-3, -1, 1, 3))
    ]
    assert not selection_risk([*opposite[:3], opposite[0]])
    risk = selection_risk([*opposite, opposite[0]])
    assert risk["paths"] == 4 and risk["splits"] == 252 and risk["pbo"] == 1 and risk["nonpositive"] == 1
    steady = [[(-1) ** (j % 2) + i for j in range(200)] for i in (0.2, 0.5, 0.6, 0.9)]
    assert selection_risk(steady)["pbo"] == 0
    assert not selection_risk([row[:40] for row in steady])


@pytest.mark.parametrize("condition", ["nested", "changing", "other_stock"])
async def test_only_verified_compatible_resting_sales_allow_entry(engine, monkeypatch, condition):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    order = dict(symbol=SYMBOL, side="sell", type="limit", shares=1, filled=0, id="core", limit_price=120)
    if condition == "nested":
        order.update(order_class="oco", legs=[order | dict(id="child", type="stop", stop_price=96)])
    elif condition == "changing":
        order.update(status="pending_replace")
    else:
        order.update(symbol="WRONG")
    b.working = [order]
    if condition == "other_stock":

        async def all_open(_):
            return b.working

        monkeypatch.setattr(b, "open_orders", all_open)
    with pytest.raises(trading.TradingRefused):
        await desk.prepare_intraday(row["id"], 2)
    assert not b.cancelled and not b.sent


@pytest.mark.parametrize("risk", ["zero", "cancel", "quantity", "thin", "indicative", "core_id", "tif"])
async def test_unverified_exit_preserves_every_order_and_reports_a_block(engine, monkeypatch, risk):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    b.working = [
        dict(symbol=SYMBOL, side="sell", type="limit", shares=3, filled=0, id="core", limit_price=115)
    ]
    await sign(b, desk, row)
    await desk.advance_intraday()
    parent = b.fill()
    if risk == "zero":
        parent.update(status="canceled", filled=0)
    elif risk == "cancel":
        parent["legs"][1].update(status="pending_cancel")
    elif risk == "quantity":
        parent["legs"][1].update(shares=1)
    elif risk == "core_id":
        parent["legs"][0].update(id="core")
    elif risk == "tif":
        parent.update(time_in_force="gtc")
    else:
        original = b.quotes

        async def quotes(names):
            data = await original(names)
            data[SYMBOL].update({"bid_size": 1} if risk == "thin" else {"quote_regular": False})
            return data

        monkeypatch.setattr(b, "quotes", quotes)
    b.now = row["context"]["until"]
    assert (await desk.advance_intraday())["state"] == "blocked"
    assert not await desk.advance_intraday()
    assert not b.cancelled and len(b.sent) == 1


async def test_partial_profit_and_pending_sibling_require_both_original_receipts(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch)
    await sign(b, desk, row)
    await desk.advance_intraday()
    parent = b.fill()
    profit, stop = parent["legs"]
    profit.update(status="partially_filled", filled=1, average=104)
    stop.update(shares=1)
    b.shares[SYMBOL] -= 1
    assert (await desk.advance_intraday())["context"]["remaining"] == 1
    profit.update(status="filled", filled=2)
    stop.update(status="pending_cancel")
    b.shares[SYMBOL] -= 1
    assert (await desk.advance_intraday())["state"] == "open"
    assert not await desk.advance_intraday()
    stop.update(status="canceled")
    assert (await desk.advance_intraday())["state"] == "closed"
    assert not b.cancelled and len(b.sent) == 1


async def test_an_event_filter_does_not_buy_history_or_models_until_it_has_a_receipt(engine, monkeypatch):  # noqa: F811
    import advisor.store as st

    b = Market()
    await trading_desk(engine, b)
    lab = engine.intraday
    plan = study(
        news_minutes=15,
        signals=[
            rules.Signal(
                minute=30, lookback=2, interval=1, until=33, rank="news", threshold_bp=0, direction="either"
            )
        ],
    )

    async def backtest():
        key = lab.start((await lab.preview(plan))["token"])["id"]
        await lab.running[key]
        return engine.store.intraday_run(key)

    missing = await backtest()
    assert missing["state"] == "failed" and missing["context"]["error"] == "no_news"
    assert not b.reads
    now = datetime.fromtimestamp(OPEN + 31 * 60 + 20, UTC)
    monkeypatch.setattr(st, "utcnow", lambda: now)
    engine.store.add_news(
        dict(
            uid="event",
            source="alpaca",
            published_at=iso(now),
            symbols=[SYMBOL],
            title="Nvidia announces new $10 billion chip contract",
        )
    )
    ok = await backtest()
    assert ok["state"] == "complete"
    assert ok["context"]["counts"]["closed"] == ok["context"]["windows"][0]["trades"] == 1
    assert ok["context"]["years"]["2025"] == ok["context"]["metrics"]
    assert lab.status()["news_since"] == iso(now)
    await lab.activate(ok["id"])
    monkeypatch.setattr(intraday, "utcnow", b.at)
    monkeypatch.setattr(intraday, "market_day", lambda *_: DAY)
    lab.present(ok["id"], "tab")
    reads = b.reads
    await lab.scan()
    assert b.reads == reads and not engine.store.intraday_recent()
    b.now += 120
    original = b.intraday_minutes

    async def check(names, start, end):
        assert (start, end) == (OPEN + 30 * 60, OPEN + 32 * 60)
        return await original(names, start, end)

    monkeypatch.setattr(b, "intraday_minutes", check)
    await lab.scan()
    (row,) = engine.store.intraday_recent()
    event = engine.store.intraday_days(ok["id"])[0]["context"]["events"][0]
    assert row["context"]["signal"] == event["signal"] and not b.sent
    assert row["context"]["signal"]["news"][0]["age_sec"] == 40
    export = "".join(lab.fills_csv(ok["id"])).splitlines()
    assert len(export) == 2 and export[1].startswith("2025-10-09,1,NVDA,32,34,")
    assert "chip contract" not in export[1] and b.account_id not in export[1]


async def test_the_limit_must_cover_slippage_on_both_quote_paths(engine, monkeypatch):  # noqa: F811
    b, desk, row = await setup_day(engine, monkeypatch, slippage_bp=2)
    ticket = row["context"]["ticket"]
    bid, ask = ticket["limit_price"] - 0.02, ticket["limit_price"] - 0.01
    s = desk._intraday_spec(row)
    book = dict(bid=bid, ask=ask, size=100)
    assert rules.fill(s, ticket, b.rows, 32, book=book)["state"] == "miss"
    existing = await b.quotes([SYMBOL])
    existing[SYMBOL].update(bid=bid, ask=ask)

    async def quotes(names):
        return existing

    monkeypatch.setattr(b, "quotes", quotes)
    with pytest.raises(trading.TradingRefused):
        await desk.prepare_intraday(row["id"], 1)
    assert not b.sent and not b.cancelled


@pytest.mark.parametrize("filled", [True, False])
async def test_live_and_replay_wait_until_after_the_exit_or_missed_entry_minute(
    engine,  # noqa: F811
    monkeypatch,
    filled,
):
    # A scan scheduled for :00 is actually read at :32, when the position might
    # already be flat. Its signal still belongs to the minute of the previous exit.
    last = 62 if filled else 32
    signals = [dict(minute=m, lookback=m) for m in (30, last, last + 1)]
    b, desk, row = await setup_day(engine, monkeypatch, signals=signals, daily_trades=2)
    lab = engine.intraday
    await sign(b, desk, row)
    if filled:
        assert (await desk.advance_intraday())["state"] == "entry"
        parent = b.fill()
        assert (await desk.advance_intraday())["state"] == "open"
        b.now = row["context"]["until"] + 2
        profit, stop = parent["legs"]
        profit.update(status="filled", filled=2, average=103, filled_at=iso(b.at()))
        stop.update(status="canceled")
        b.shares[SYMBOL] = 40
        assert (await desk.advance_intraday())["state"] == "closed"
    else:
        b.power = 0
        assert (await desk.advance_intraday())["state"] == "miss"
        b.power = 50000
        # Replay the same three slots with the first entry missed on price.
        b.rows[32] = [101, 101, 101, 101, 50000]
    policy = engine.store.intraday_run(row["run_id"])["context"]["policy"]
    params = study(signals=signals, daily_trades=2)
    _, simulated = await lab._session(
        intraday.Tape(engine), params, policy, initial_meter(), OPEN, 390, {SYMBOL: b.rows}, [], Counter()
    )
    assert [e["signal"]["minute"] for e in simulated["events"]] == [30, last + 1]
    b.now = OPEN + last * 60 + 35
    await lab.scan()
    assert not lab.status()["ideas"]
    b.now += 60
    await lab.scan()
    (next_idea,) = lab.status()["ideas"]
    assert next_idea["context"]["signal"]["minute"] == last + 1


async def test_decision_criteria_are_routed_by_observed_move_and_part_of_replay(engine):  # noqa: F811
    from advisor.decision_wire import Choice

    agents = Agents(engine)
    calls = []
    model = "liquid/d1.3-ultra"

    async def ask(state, question, historical):
        calls.append(question["verdict"]["instructions"])
        assert historical
        return SimpleNamespace(tokens=45, model=model, answers={"verdict": Choice("take", 0.99, 0.99, {})})

    engine.jev = SimpleNamespace(model_id=model, intraday=ask, mode=lambda _: "on")
    up = rules.Step(agent="decision", action="plan", when="up")
    down = rules.Step(agent="decision", action="plan", when="down", test="reversal")
    s = study(steps=[up, down]).strategy
    c = rules.candidate(s, 0, 30, {SYMBOL: prices()}, {})
    policy = await agents.policy(s)
    old = await agents.policy(study(steps=[up]).strategy)
    assert "checks" in policy and "checks" not in old
    meter = initial_meter()
    for move, expected in ((105, "trend"), (-110, "reversal")):
        evidence = c | {"move_bp": move}
        plan = await agents.evaluate(s, evidence, policy, meter)
        assert plan["eligible"] and [r["test"] for r in plan["trace"]] == [expected]
        assert await agents.evaluate(s, evidence, policy, meter) == plan
    assert meter["decision"] == meter["hits"] == len(calls) == 2
    assert "Is the price rising" in calls[0] and "begun to reverse" in calls[1]
    prompt = "Is trading activity above the threshold?"
    custom = rules.Step(agent="decision", action="filter", test="custom", focus=prompt)
    other = study(steps=[custom]).strategy
    await agents.evaluate(other, c, await agents.policy(other), meter)
    assert calls[-1].endswith(prompt)
    news = rules.Step(agent="decision", test="fresh_news")
    event = study(steps=[news], news_minutes=5).strategy
    plan = await agents.evaluate(event, c, await agents.policy(event), meter)
    assert not plan["eligible"] and plan["trace"][0]["agent"] == "rule" and len(calls) == 3
    with pytest.raises(ValidationError):
        study(steps=[news])
    for args in (
        {"agent": "decision", "focus": " "},
        {"agent": "rule"},
        {"agent": "decision", "action": "confirm", "focus": prompt},
    ):
        with pytest.raises(ValidationError):
            rules.Step(**args, test="custom")


def test_one_share_floor_is_for_research_only_and_preserves_explicit_and_legacy_caps():
    s = study().strategy
    high = {"price": 2400}
    assert s.fund_one_share and s.capital == 100000 and s.ticket_usd == 1000
    assert rules.envelope(s, high, 10, replay=True)["shares"] == 1
    live = s.live_defaults()
    assert live.daily_loss == 50
    assert not rules.envelope(s, high, 10, funds=live, replay=True)
    assert not rules.envelope(s, high, 10)
    for update, reason in [
        ({"capital": 1200}, "capital_limit"),
        ({"daily_loss": 1}, "loss_limit"),
        ({"fund_one_share": False}, "ticket_limit"),
    ]:
        limited = s.model_copy(update=update)
        assert not rules.envelope(limited, high, 10, replay=True)
        assert rules.size_issue(limited, high) == reason
    penny = {"price": 1.001}
    assert not rules.envelope(s, penny, 10, replay=True)
    assert rules.size_issue(s, penny) == "price_tick"
    assert not rules.envelope(s, high, 10, loss_used=999, replay=True)
    old = study(ticket_usd=100).strategy
    assert not old.fund_one_share and old.capital == 10000 and old.daily_loss == 50
    assert not rules.envelope(old, high, 10, replay=True)
    assert old.live_defaults().ticket_usd == 100


async def test_only_live_limits_can_change_and_no_rerun_or_fill_edit_follows(tmp_path):
    app = create_app(config(tmp_path))
    lab = app.state.engine.intraday
    prefix = "intraday/runs/"
    limits = dict(ticket_usd=20000, daily_loss=25, max_shares=2, reserve_usd=2500)
    body = dict(confirmed=True, funding=limits, funding_revision=0)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://advisor.test/api"
    ) as c:
        preview = await lab.preview(study(ticket_usd=100))
        key = lab.start(preview["token"])["id"]
        await lab.running[key]
        url = prefix + key
        original = (await c.get(url)).json()
        assert original["state"] == "complete" and original["funding"] is None
        assert original["context"]["elapsed_ms"] >= 0
        assert original["context"]["reads"]["minutes"] == 1
        assert not (await c.get("intraday")).json()["active"]
        for change in (
            {"ticket_usd": True},
            {"daily_loss": 0},
            {"reserve_usd": -1},
            {"max_shares": 0.5},
            {"max_shares": True},
            {"ticket_usd": None},
            {"fund_one_share": True},
            {"capital": 20000},
            {"hold": 15},
        ):
            assert (
                await c.post(url + "/activate", json=body | {"funding": limits | change})
            ).status_code == 422
        for patch in (
            {"confirmed": False},
            {"confirmed": 1},
            {"funding_revision": False},
            {"funding": {"ticket_usd": 1}},
            {"stop_bp": 1},
        ):
            assert (await c.post(url + "/activate", json=body | patch)).status_code == 422
        assert not lab.store.intraday_active()
        assert (await c.post(url + "/activate", json=body)).status_code == 200
        assert lab.store.intraday_active()["funding"] == limits
        stale = await c.post(url + "/activate", json=body)
        assert stale.status_code == 409 and stale.json()["detail"] == "funding_changed"
        assert (await c.post(url + "/activate", json=body | {"funding_revision": 1})).status_code == 200
        assert lab.store.intraday_active()["funding_revision"] == 1
        assert (await c.post("intraday/pause")).status_code == 200
        assert not lab.store.intraday_active()
        paused = await c.post(url + "/activate", json=body | {"funding_revision": 1, "expected_watch": key})
        assert paused.status_code == 409 and not lab.store.intraday_active()
        assert (await c.post(url + "/activate", json={"confirmed": True})).status_code == 200
        now = (await c.get(url)).json()
        assert now["funding"] == limits and now["funding_revision"] == 2
        assert all(now[k] == original[k] for k in ("spec", "context", "created_at", "curve", "days", "state"))
        assert not lab.running and len(lab.store.intraday_history()) == 1
        assert not lab.store.intraday_recent() and not lab.presence()
    await app.state.engine.stop()


async def test_resizing_retires_a_preview_and_rechecks_new_limits_at_the_desk(engine, monkeypatch):  # noqa: F811
    b, desk, old = await setup_day(
        engine, monkeypatch, ticket_usd=150, signals=[{}, {"minute": 35, "lookback": 35}]
    )
    lab, key = engine.intraday, old["run_id"]
    before = engine.store.intraday_run(key)
    assert old["context"]["ticket"]["shares"] == 1
    preview = await desk.prepare_intraday(old["id"], 1)
    funds = rules.LiveFunds(ticket_usd=20000, daily_loss=10, reserve_usd=2000, max_shares=3)
    await lab.activate(key, funds, revision=before["funding_revision"])
    assert not lab.presence() and engine.store.intraday_live(old["id"])["state"] == "expired"
    with pytest.raises(trading.TradingRefused):
        await desk.authorise_intraday(old["id"], preview["confirmation"])
    b.now += 300
    lab.present(key, "tab")
    await lab.scan()
    new = engine.store.intraday_recent()[0]
    assert new["state"] == "idea" and new["context"]["ticket"]["shares"] == 3
    assert new["context"]["funding"] == funds.model_dump()
    assert engine.store.intraday_run(key)["spec"] == before["spec"]
    assert not rules.same_watch(engine.store.intraday_active(), old)
    with pytest.raises(trading.TradingRefused):
        await desk.prepare_intraday(new["id"], 4)
    shown = await desk.prepare_intraday(new["id"], 3)
    assert shown["reserve"] == 2000 and shown["notional"] > 150
    b.power = 2200
    with pytest.raises(trading.TradingRefused):
        await desk.authorise_intraday(new["id"], shown["confirmation"])
    assert not b.sent and not b.cancelled


async def test_funding_cannot_invalidate_or_resize_a_signed_plan(engine, monkeypatch):  # noqa: F811
    b, desk, idea = await setup_day(engine, monkeypatch)
    await sign(b, desk, idea)
    lab = engine.intraday
    signed, run = engine.store.intraday_busy(), engine.store.intraday_active()
    with pytest.raises(IntradayError, match="funding_busy"):
        await lab.activate(run["id"], rules.LiveFunds(**(run["funding"] | {"ticket_usd": 5})))
    assert engine.store.intraday_busy() == signed and engine.store.intraday_active() == run
    assert lab.presence() and not b.sent
    b.power = 50000
    assert (await desk.advance_intraday())["state"] == "entry"
    assert len(b.sent) == 1 and int(b.sent[0]["qty"]) == 2


async def test_exit_replay_requires_one_full_bid_and_never_improves_the_sale(engine):  # noqa: F811
    calls = []

    def quote(second, price, size):
        return {
            "t": intraday.stamp(OPEN + second),
            "bp": price,
            "ap": price + 0.01,
            "as": 10,
            "bs": size,
            "c": ["R"],
        }

    def handle(req):
        q = dict(req.url.params)
        assert req.method == "GET" and q["feed"] == "sip" and q["sort"] == "asc"
        calls.append(q)
        if q["limit"] == "100":
            assert q["end"] == intraday.stamp(OPEN + 3)
            return httpx.Response(200, json={"quotes": {SYMBOL: [quote(0, 100, 1)]}})
        assert q["end"] == intraday.stamp(OPEN + 30)
        if "page_token" not in q:
            return httpx.Response(
                200,
                json={
                    "quotes": {SYMBOL: [quote(0, 100, 1), quote(1, 100, 1), quote(2, 90, 3) | {"c": ["X"]}]},
                    "next_page_token": "next",
                },
            )
        assert q["page_token"] == "next"
        return httpx.Response(
            200, json={"quotes": {SYMBOL: [quote(4, 101, 2), quote(5, 102, 2), quote(31, 103, 10)]}}
        )

    http = http_with(handle)
    market = Alpaca(http, "PK123", "secret")
    try:
        tape = intraday.Tape(SimpleNamespace(store=engine.store, research=SimpleNamespace(market=market)))
        small = await tape.book(SYMBOL, OPEN, closing_shares=100)
        assert small["bid_size"] == 100 and len(calls) == 1
        full = await tape.book(SYMBOL, OPEN, closing_shares=119)
        assert full["first"] == small and full["bid"] == 101 and full["bid_size"] == 200
        assert full["late"] and len(calls) == 3
        assert await tape.book(SYMBOL, OPEN, closing_shares=119) == full
        assert tape.reads["depth_hits"] == 1 and len(calls) == 3
        assert await tape.book(SYMBOL, OPEN) == small
        thin = await tape.book(SYMBOL, OPEN, closing_shares=250)
        assert thin == small and len(calls) == 5
        s = study(capital=30000, ticket_usd=12000, daily_loss=300).strategy
        order = rules.envelope(s, {"price": 100}, 5)
        assert order["shares"] == 119
        book = {"bid": 99.99, "ask": 100.01, "size": 1000}

        def result(exit_book):
            return rules.fill(s, order, prices(), 32, book=book, liquidation=exit_book)

        assert result(small)["state"] == "exit_thin"
        assert result(full)["sell"] == pytest.approx(100 * (1 - s.slippage_bp / 10000))
        assert result(full | {"bid": 99})["sell"] == pytest.approx(99 * (1 - s.slippage_bp / 10000))
    finally:
        await http.close()


async def test_legacy_report_explains_thin_bid_and_rounding_without_salvaging_partial_profit(tmp_path):
    app = create_app(config(tmp_path))
    st = app.state.engine.store
    spec = study(ticket_usd=100).model_dump(mode="json")
    del spec["strategy"]["fund_one_share"]
    info = {
        "counts": {"gap": 1, "sizing": 2},
        "error": "gap",
        "metrics": {"net": 42, "sharpe": 5},
        "tail": {"sharpe": 7},
    }
    st.intraday_create("prior", spec, info)
    signal = dict(symbol=SYMBOL, slot=0, price=101)
    saved = {
        "events": [
            dict(signal=signal, state="sizing"),
            dict(signal=signal | {"price": 1.001}, state="sizing"),
            dict(signal=signal, state="gap", exit_book=dict(bid=99, bid_size=100), ticket=dict(shares=119)),
        ]
    }
    st.intraday_day("prior", DAY.isoformat(), 0, saved)
    st.intraday_progress("prior", info, "failed")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://advisor.test/api"
    ) as c:
        url = "intraday/runs/prior"
        view = (await c.get(url)).json()
        for run in (view, (await c.get("intraday")).json()["history"][0]):
            assert run["context"]["metrics"] == {"net": 42, "sharpe": None}
            assert run["context"]["tail"]["sharpe"] is None
        d = view["diagnostics"]
        assert d["sizes"]["price_tick"] == d["sizes"]["ticket_limit"] == d["short_bids"] == 1
        assert d["examples"] == [dict(day=str(DAY), symbol=SYMBOL, shares=119, available=100)]
        assert [e["explanation"] for e in view["days"][0]["context"]["events"]] == [
            "ticket_limit",
            "price_tick",
            "thin",
        ]
        assert (await c.post(url + "/activate", json={"confirmed": True})).status_code == 409
        assert not st.intraday_active()
        assert st.intraday_days("prior")[0]["context"] == saved
        assert st.intraday_run("prior")["context"] == info
    await app.state.engine.stop()


async def test_an_unpriced_exit_cannot_be_applied_or_free_up_the_next_window(engine):  # noqa: F811
    class ThinBook(Market):
        async def intraday_quote(self, symbol, at, *, window=3, min_bid_size=0):
            if min_bid_size:
                assert min_bid_size == 119 and window == 30
            return dict(at=intraday.stamp(at), bid=99.99, ask=100.01, size=1000, bid_size=100)

    broker = ThinBook()
    await trading_desk(engine, broker)
    lab = engine.intraday
    spec = study(
        capital=30000,
        ticket_usd=12000,
        daily_loss=300,
        hold=5,
        daily_trades=2,
        signals=[{}, {"minute": 50, "lookback": 50}],
    ).model_copy(update={"execution": "quotes"})
    key = lab.start((await lab.preview(spec))["token"])["id"]
    await lab.running[key]
    run = engine.store.intraday_run(key)
    assert run["state"] == "failed" and run["context"]["error"] == "exit_thin"
    assert run["context"]["counts"]["signals"] == run["context"]["counts"]["exit_thin"] == 1
    assert run["context"]["metrics"]["net"] == 0
    assert lab.diagnostics(run, [])["short_bids"] == 1
    with pytest.raises(IntradayError, match="incomplete"):
        await lab.activate(key, spec.strategy.live_defaults())
    assert not engine.store.intraday_active() and not broker.sent


async def test_a_new_live_limit_discards_an_inflight_model_answer_for_the_same_run(engine, monkeypatch):  # noqa: F811
    broker, _, row = await setup_day(engine, monkeypatch, signals=[{}, {"minute": 35, "lookback": 35}])
    lab = engine.intraday
    first = engine.store.intraday_active()
    broker.now += 300
    lab.present(first["id"], "tab")
    evaluate = lab.agents.evaluate

    async def resize(*args, **kwargs):
        result = await evaluate(*args, **kwargs)
        limits = rules.LiveFunds(**(first["funding"] | {"ticket_usd": 5}))
        await lab.activate(first["id"], limits, revision=first["funding_revision"])
        lab.present(first["id"], "tab")
        return result

    monkeypatch.setattr(lab.agents, "evaluate", resize)
    await lab.scan()
    assert engine.store.intraday_active()["funding"]["ticket_usd"] == 5
    assert engine.store.intraday_live(row["id"])["state"] == "expired"
    assert len(engine.store.intraday_recent()) == 1 and not broker.sent
    await lab.scan()
    assert lab.issue == "ticket_limit" and not engine.store.intraday_busy()


async def recurring(engine, monkeypatch, *, signed=True, shares=2):  # noqa: F811
    broker = Market()
    desk, gate, _ = await trading_desk(engine, broker)
    engine.password_set = lambda: gate.required
    engine.settings.update({"trading": {"standing": True}})
    lab = engine.intraday
    desk.intraday_present = lab.presence
    desk.intraday_check = lab.last_check
    key = lab.start((await lab.preview(study(steps=[{"agent": "rule", "test": "trend"}])))["token"])["id"]
    await lab.running[key]
    assert engine.store.intraday_run(key)["state"] == "complete"
    for module in (trading, intraday):
        monkeypatch.setattr(module, "utcnow", broker.at)
        monkeypatch.setattr(module, "market_day", lambda: DAY)
    broker.now = OPEN + 20 * 60
    funds = rules.LiveFunds(ticket_usd=575, daily_loss=50, max_shares=shares, reserve_usd=700)
    preview = await lab.preview_mandate(key, funds, 0, "", 0, desk.intraday_account)
    assert preview["paper"] and preview["funding"] == funds.model_dump()
    assert not broker.sent and not engine.store.intraday_mandate()
    if signed:
        await lab.authorise_mandate(key, preview["confirmation"], desk.intraday_account)
    return broker, desk, key, preview


@pytest.mark.parametrize(("shares", "expected"), [(1, 1), (2, 2), (0, 5)])
async def test_once_confirmed_rules_can_run_without_a_tab_only_for_the_approved_size(
    engine,  # noqa: F811
    monkeypatch,
    shares,
    expected,
):
    b, desk, key, preview = await recurring(engine, monkeypatch, shares=shares)
    lab = engine.intraday
    grant = engine.store.intraday_mandate()
    assert lab.ready() and not lab.presence() and not lab.present(key, "another")
    with pytest.raises(IntradayError):
        await lab.authorise_mandate(key, preview["confirmation"], desk.intraday_account)
    assert grant == engine.store.intraday_mandate()
    b.now = OPEN + 30 * 60 + 35
    assert await engine._intraday_cycle() == 1
    row = engine.store.intraday_pending_idea()
    assert row and not lab.status()["ideas"]
    assert grant["id"] not in str(lab.status()) and b.account_id not in str(lab.status())
    with pytest.raises(trading.TradingRefused):
        await desk.prepare_intraday(row["id"], 1)
    first, second = await asyncio.gather(desk.arm_from_mandate(), desk.arm_from_mandate())
    armed = first or second
    assert bool(first) != bool(second)
    assert armed["state"] == "armed" and not b.sent
    assert armed["context"]["ticket"]["shares"] == expected
    lab.lost_focus()
    assert not await desk.advance_intraday()
    b.now = row["context"]["due"]
    read = b.account

    async def delayed_read():
        await asyncio.sleep(0)  # Both workers see the armed state before the first broker response.
        return await read()

    b.account = delayed_read
    await asyncio.gather(desk.advance_intraday(), desk.advance_intraday())
    assert len(b.sent) == 1 and int(b.sent[0]["qty"]) == expected
    assert b.sent[0]["order_class"] == "bracket"
    await lab.activate("")
    assert not engine.store.intraday_mandate()
    assert engine.store.intraday_busy()["state"] == "entry"
    b.fill(qty=expected)
    assert (await desk.advance_intraday())["state"] == "open"


@pytest.mark.parametrize(
    "event", ["pause", "preview_expired", "inflight_pause", "account", "paper", "model", "settings"]
)
async def test_a_recurring_preview_cannot_be_repurposed(engine, monkeypatch, event):  # noqa: F811
    b, desk, key, preview = await recurring(engine, monkeypatch, signed=False)
    lab = engine.intraday
    read = desk.intraday_account
    if event == "pause":
        await lab.activate("")
    elif event == "inflight_pause":

        async def read():
            account = await desk.intraday_account()
            await lab.activate("")
            return account
    elif event == "preview_expired":
        lab._mandate_preview["expires"] = 0
    elif event == "account":
        b.account_id = "replacement"
    elif event == "paper":
        b.paper = False
    elif event == "settings":
        engine.settings.update({"trading": {"standing": False}})
    else:
        engine.store.execute(
            "UPDATE intraday_runs SET spec=json_set(spec,'$.strategy.steps[0].agent','decision')"
        )
    with pytest.raises((IntradayError, trading.TradingRefused)):
        await lab.authorise_mandate(key, preview["confirmation"], read)
    assert not engine.store.intraday_mandate() and not b.sent


@pytest.mark.parametrize(
    "reason",
    [
        "pause",
        "account",
        "paper",
        "settings",
        "budget",
        "late",
        "quantity",
        "unknown",
        "warning",
        "change",
        "restart",
        "resize",
        "changed_rule",
        "stale_quote",
        "during_read",
    ],
)
async def test_recurring_entry_is_rechecked_and_never_replayed(engine, monkeypatch, reason):  # noqa: F811
    b, desk, key, preview = await recurring(engine, monkeypatch)
    lab, st = engine.intraday, engine.store
    b.now = OPEN + 30 * 60 + 35
    await lab.scan()
    idea = st.intraday_pending_idea()
    if reason == "quantity":
        altered = idea["context"]["ticket"] | {"shares": 1}
        st.intraday_change(idea, "idea", ticket=altered)
    elif reason == "warning":

        async def warning(_):
            return ["new broker warning"]

        b.review_order = warning
    elif reason == "resize":
        await lab.activate(key, rules.LiveFunds.model_validate(preview["funding"] | {"max_shares": 4}))
    elif reason == "during_read":
        before = b.quotes

        async def quotes(symbols):
            await lab.activate("")
            return await before(symbols)

        b.quotes = quotes
    await desk.arm_from_mandate()
    if reason == "pause":
        await lab.activate("")
    elif reason == "account":
        b.account_id = "changed"
        await engine.research.refresh_portfolio()
        assert not lab.ready()
    elif reason == "paper":
        b.paper = False
    elif reason == "settings":
        engine.apply_settings({"trading": {"standing": False}})
    elif reason == "budget":
        b.power = 800
    elif reason == "change":
        b.shares[SYMBOL] += 1
    elif reason == "unknown":
        b.failure, b.arrives_anyway = NO_ANSWER, True
    elif reason == "stale_quote":
        b.age = 10
    elif reason == "restart":
        recovered = intraday.Intraday(engine)
        assert recovered.ready() and not recovered.presence()
        assert st.intraday_live(idea["id"])["state"] == "expired"
        await recovered.scan()
        assert not st.intraday_pending_idea()
    elif reason == "changed_rule":
        st.execute("UPDATE intraday_runs SET spec=json_set(spec,'$.strategy.target_bp',400)")
    if reason in ("resize", "pause", "account", "settings", "during_read"):
        assert not st.intraday_mandate()
    b.now = idea["context"]["due"] + (9 if reason == "late" else 0)
    await desk.advance_intraday()
    await desk.advance_intraday()
    if reason == "unknown":
        assert len(b.sent) == 1 and st.intraday_busy()["state"] == "blocked"
    else:
        assert not b.sent and not st.intraday_busy()
    assert not b.cancelled


async def test_one_signature_covers_a_new_day_after_restart_without_replaying_yesterday(engine, monkeypatch):  # noqa: F811
    b, desk, _, _ = await recurring(engine, monkeypatch)
    grant = engine.store.intraday_mandate()
    b.now = OPEN + 30 * 60 + 35
    await engine.intraday.scan()
    first = await desk.arm_from_mandate()
    b.now = first["context"]["due"]
    await desk.advance_intraday()
    parent = b.fill()
    await desk.advance_intraday()
    b.now += 60
    parent["legs"][0].update(status="filled", filled=2, average=103, filled_at=iso(b.at()))
    parent["legs"][1].update(status="canceled")
    b.shares[SYMBOL] = 40
    assert (await desk.advance_intraday())["state"] == "closed"

    # Move the test calendar, prices and broker clock together by one trading day.
    monkeypatch.setitem(globals(), "OPEN", OPEN + 86400)
    monkeypatch.setitem(globals(), "DAY", DAY + timedelta(days=1))
    b.now = OPEN + 30 * 60 + 35
    lab = intraday.Intraday(engine)
    desk.intraday_check = lab.last_check
    assert lab.ready() and not lab.presence() and grant == engine.store.intraday_mandate()
    await lab.scan()
    second = await desk.arm_from_mandate()
    assert second["day"] == DAY.isoformat() and second["id"] != first["id"]
    b.now = second["context"]["due"]
    assert (await desk.advance_intraday())["state"] == "entry"
    assert len(b.sent) == 2 and b.sent[0]["client_order_id"] != b.sent[1]["client_order_id"]


async def test_only_windows_after_signature_are_eligible(engine, monkeypatch):  # noqa: F811
    b, desk, key, preview = await recurring(engine, monkeypatch, signed=False)
    lab = engine.intraday
    b.now = OPEN + 30 * 60 + 33
    await lab.authorise_mandate(key, preview["confirmation"], desk.intraday_account)
    await lab.scan()
    assert not engine.store.intraday_recent()
    await lab.activate("")
    assert not engine.store.intraday_mandate()
    assert not intraday.Intraday(engine).ready() and not b.sent


async def test_automation_requires_a_real_complete_rule_replay_and_its_own_consent_endpoint(tmp_path):
    app = service_app(config(tmp_path, password="correct horse"))
    e = app.state.engine
    broker = Market()
    try:
        await trading_desk(e, broker)
        e.settings.update({"trading": {"standing": True}})
        lab = e.intraday
        key = lab.start((await lab.preview(study()))["token"])["id"]
        await lab.running[key]
        url = f"intraday/runs/{key}/automation"
        body = dict(
            funding=dict(ticket_usd=500, max_shares=1, daily_loss=50, reserve_usd=250),
            funding_revision=0,
            expected_watch="",
            expected_revision=0,
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://advisor.test/api/"
        ) as c:
            assert (await c.post(url + "/preview", json=body)).status_code == 401
            assert (await c.post("login", json={"password": "correct horse"})).status_code == 200
            assert (await c.post(url + "/preview", json=body | {"paper": False})).status_code == 422
            assert (await c.post(url + "/preview", json=body | {"funding_revision": 99})).status_code == 409
            assert (await c.post(url, json={"confirmed": True, "confirmation": "unknown"})).status_code == 409
            preview = (await c.post(url + "/preview", json=body)).json()
            assert preview["paper"] and not e.store.intraday_active()
            for flag in (False, 1, "true"):
                assert (
                    await c.post(url, json={"confirmation": preview["confirmation"], "confirmed": flag})
                ).status_code == 422
            data = {"confirmed": True, "confirmation": preview["confirmation"]}
            assert (await c.post(url, json=data)).status_code == 200
            assert (await c.post(url, json=data)).status_code == 409
            state = (await c.get("intraday")).json()
            assert state["automation"]["paper"] and state["active"]["funding"] == body["funding"]
            assert broker.account_id not in str(state) and not broker.sent
            assert (await c.post("intraday/pause")).status_code == 200
            assert not e.store.intraday_mandate()
            run = e.store.intraday_run(key)
            funds = rules.LiveFunds(**body["funding"])
            for invalid in (
                run | {"state": "failed"},
                run | {"context": run["context"] | {"source": "demo"}},
                run | {"spec": study(steps=[{"agent": "decision"}]).model_dump(mode="json")},
            ):
                assert not rules.mandate_terms(invalid, funds)
    finally:
        await e.stop()


async def test_composed_filters_use_only_their_window_and_matched_headlines(engine):  # noqa: F811
    s = study(
        signals=[{}, {"news_pattern": "Grant|approval", "rank": "news", "interval": 5, "until": 60}],
        news_minutes=15,
        steps=[
            {
                "agent": "rule",
                "test": "conditions",
                "windows": [2],
                "conditions": [
                    {"metric": "news_age_sec", "op": "lte", "value": 30},
                    {"metric": "dollars", "op": "gte", "value": 5000000},
                ],
            }
        ],
    ).strategy
    bars = {SYMBOL: prices()}
    news = [{"headline": "Irrelevant", "age_sec": n} for n in range(5)]
    assert rules.candidate(s, 1, 30, bars, {SYMBOL: news}) is None
    stories = {SYMBOL: [*news, {"headline": "GRANT awarded", "age_sec": 40}]}
    second = rules.candidate(s, 1, 30, bars, stories)
    assert len(second["news"]) == 1
    a = Agents(engine)
    result = await a.evaluate(s, second, {}, initial_meter())
    assert not result["eligible"]
    first = rules.candidate(s, 0, 30, bars, {})
    assert (await a.evaluate(s, first, {}, initial_meter()))["eligible"]
    any_check = s.steps[0].model_copy(update={"match": "any"})
    assert rules.rule(any_check, second)
    assert not rules.rule(s.steps[0], first)
    for change in ({"windows": [3]}, {"windows": [True]}, {"agent": "decision"}, {"conditions": []}):
        with pytest.raises(ValidationError):
            study(news_minutes=15, steps=[s.steps[0].model_dump() | change])
    with pytest.raises(ValidationError):
        study(signals=[{"news_pattern": "a||b"}], news_minutes=5)


async def test_open_intraday_drafts_follow_their_own_thread_only(engine):  # noqa: F811
    store = engine.store
    answer = store.add_assistant(9, "assistant")
    door = Door(answer, {}, {}, (), [], lambda n: None)
    await engine.assistant.propose_intraday(door, study().model_dump_json(), "test only")
    store.settle_assistant(answer, status="done", text="draft", work={"proposals": door.proposals})
    (proposal,) = store.intraday_drafts()
    assert proposal["study"] == study().model_dump(mode="json")
    for thread in (9, 10):
        store.add_assistant(thread, "reader", "[Intraday backtest] change morning window")
        other = store.add_assistant(thread, "assistant")
        material = engine.assistant._material(other, {})
        assert ("previous_drafts" in material) == (thread == 9)
    engine.assistant.dismiss(proposal["id"])
    assert not store.intraday_drafts() and not store.intraday_history()
