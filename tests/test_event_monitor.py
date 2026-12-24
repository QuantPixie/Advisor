"""Public discovery, scheduling and marginal costs. No external credentials or connected providers."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta
from types import SimpleNamespace

import httpx
import pytest
from test_service import a_live_plan, asking, config, engine  # noqa: F401

from advisor import event_meter, event_monitor, wording
from advisor import event_policy as policy
from advisor.api import create_app
from advisor.event_meter import Allowance, Repeated, Unavailable
from advisor.event_sources import halts
from advisor.jev import Asked, Choice
from advisor.llm import LLM
from advisor.pagereader import Page
from advisor.settings import DEFAULTS
from advisor.sources import SourceError
from advisor.store import Store
from advisor.util import MARKET_TZ, iso, market_day, utcnow


def test_simultaneous_charges_are_admitted_once_and_unanswered_requests_remain_held(tmp_path):
    filename = tmp_path / "test.sqlite3"
    first = Store(filename)
    second = Store(filename)

    def attempt(i):
        store = (first, second)[i % 2]
        return store.reserve_event(
            str(i // 2), "day", "plan", "burst", "brave", 5, total=100, individual=60, ceiling=50
        )

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            assert sum(pool.map(attempt, range(60))) == 10
        (row,) = first.event_spending("day")
        assert row["held"] == 50 and row["spent"] == 0
        item = first.one("SELECT receipt FROM event_costs LIMIT 1")["receipt"]
        assert not second.settle_event(item, 6)
        assert second.settle_event(item, 0, 20)
        assert not first.settle_event(item, 5)
        assert attempt(101)
        assert not attempt(100)
        assert first.reserve_event(
            "tomorrow", "tomorrow", "plan", "burst", "brave", 5, total=5, individual=5, ceiling=5
        )
    finally:
        first.close()
        second.close()


def test_public_query_avoids_trade_information_and_unmetered_costs_are_not_brave():
    for query in ("buy 50 shares", "my account", "买入 500 股", "BIS\nhttps://example.org", "token XYZ"):
        with pytest.raises(ValueError):
            policy.Recipe(methods=["search"], query=query)
    for url in ("http://example.test", "https://a.b?foo", "https://user@example.test/"):
        with pytest.raises(ValueError):
            policy.Recipe(methods=["page"], url=url)
    event = {"what": "法院裁定 1:26-cv-12345", "when": "", "outcomes": []}
    recipe = policy.recipe_for(event, "EXM", False)
    assert "court order" in recipe.query
    now = utcnow()
    spec = policy.make_terms("EXM", event, recipe, now)
    available = {"search": True, "quick": True}
    rss = policy.estimate(spec, now, available, 42, news_per_day=1000)
    assert rss["daily_usd"] == 0.042 and not rss["burst_usd"]
    paid = policy.estimate(spec, now, available | {"brave": True}, 42, news_per_day=1000)
    assert paid["daily_usd"] == 0.282 and paid["burst_usd"] == 0.02


LATER = "\n后续报道记在事件狙击页，不再逐条提醒。"


@pytest.fixture
def told():
    """Every alert the reader was sent."""
    return []


@pytest.fixture
def active(engine, monkeypatch, told):  # noqa: F811
    monkeypatch.setattr(engine, "config", SimpleNamespace(demo=False, public_url="http://advisor.test"))
    engine.settings.update(
        {
            "events": {"enabled": True, "paid": True},
            "sources": {"google_news": True},
            "analysis": {"web_research": True},
            "jev": {"enabled": True, "provider": "liquid", "liquid_api_key": "fake"},
        }
    )

    alert = engine.discovery._alert

    def heard(symbol, title, body, *plan):
        alert(symbol, title, body, *plan)
        (last,) = engine.store.alerts(limit=1)
        assert (last["level"], last["title"]) == ("plan", title)
        told.append((symbol, last["body"]))

    monkeypatch.setattr(engine.discovery, "_alert", heard)
    return engine.discovery


def add(discovery, *, what="EXM earnings", symbol="EXM", methods=None, query="EXM earnings"):
    req = policy.MonitorRequest(
        symbol=symbol, what=what, recipe=policy.Recipe(methods=methods or ["news", "quick"], query=query)
    )
    return discovery.save(req)


async def test_setup_from_dashboard_estimates_when_off_and_masks_key(tmp_path):
    app = create_app(config(tmp_path, password="correct horse"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://advisor.test") as c:
        base = "/api/event-monitors"
        try:
            assert (await c.get(base)).status_code == 401
            assert (await c.post("/api/login", json={"password": "correct horse"})).is_success
            req = {"what": "CPI", "recipe": {"methods": ["news", "search"], "query": "US CPI BLS"}}
            assert (await c.post(base + "/preview", json=req)).json()["spec"]["kind"] == "cpi"
            assert (await c.post(base, json=req)).status_code == 409
            for bad in (True, "5", -1, 501):
                assert (
                    await c.put("/api/settings", json={"events": {"daily_cents": bad}})
                ).status_code == 400
            opts = {
                "enabled": True,
                "paid": True,
                "daily_cents": 500,
                "brave_api_key": "fake-example-private-key",
            }
            r = await c.put("/api/settings", json={"events": opts})
            assert r.is_success and "fake-example" not in r.text
            assert "fake-example" not in (await c.get("/api/settings")).text
            result = await c.post(base, json=req)
            assert result.is_success, result.text
            row = result.json()
            route = f"{base}/{row['id']}"
            pause = {"revision": row["revision"], "active": False}
            assert (await c.put(route, json=pause)).json()["status"] == "paused"
            assert (await c.put(route, json=pause)).status_code == 409
            summary = (await c.get(base)).json()
            assert summary["limit"] == 5 and summary["calls"] == 0 and not summary["active"]
        finally:
            await app.state.engine.stop()


async def test_registers_active_events_preserves_pause_and_ends_with_plan(engine, monkeypatch):  # noqa: F811
    point = asking(None, "事件披露", "有没有公告？", "卖出", "继续", id="e1")
    broker, _, _, advice = await a_live_plan(engine, checkpoints=[point])
    d = engine.discovery
    engine.settings.update({"events": {"enabled": True}})
    d.register()
    (row,) = engine.store.monitors()
    assert row["automatic"] and row["event_id"] == "c1"
    d.toggle(row["id"], policy.MonitorAction(active=False, revision=1))
    d.register()
    assert not engine.store.monitors()
    engine.store.mark_step(advice["id"], "NVDA", "c1", status="done")
    d.register()
    assert engine.store.monitor(row["id"])["status"] == "ended"
    assert not broker.sent


async def test_one_fast_read_many_events_budget_and_cancel_after_queue(active, monkeypatch):
    d = active
    d.app.store.add_watch("EXM", "Example Inc", None)
    first = add(d)
    add(d, what="EXM quarterly report")
    at = utcnow() - timedelta(minutes=2)
    d.store.execute("UPDATE event_monitors SET changed_at=?", (iso(at),))
    calls = []

    async def fake(use, state, questions, *, reserve):
        calls.append(questions)
        assert reserve("liquid/d1.3-ultra", 100)
        return Asked({q: Choice("yes", 0.9, 0.9, {}) for q in questions}, 150, "liquid/d1.3-ultra", 120)

    monkeypatch.setattr(d.app.jev, "ask", fake)
    await d.cycle()
    rows = list(d._rows.values())
    article = dict(title="Results announced", published_at=iso(utcnow()), symbols=["EXM"], source="moomoo")
    await d._screen_one(article, rows)
    assert len(calls) == 1 and len(calls[0]) == 2
    summary = d.summary()
    assert summary["calls"] == 1 and summary["spent"] == 120 * 42 / policy.USD
    assert all(len(r["observations"]) == 1 for r in summary["items"])
    assert not d.store.event_watches()
    row = next(r for r in rows if r["id"] == first["id"])
    meter = d._meter(row)
    d.toggle(row["id"], policy.MonitorAction(active=False, revision=1))
    with pytest.raises(Unavailable):
        meter.reserve("screen", "fake", 1)
    await asyncio.sleep(0)


async def test_budget_does_not_authorise_unknown_provider_and_skips_metered_fallback(active, monkeypatch):
    d = active
    d.app.store.add_watch("EXM", "Example Inc", None)
    add(d)
    meter = d._meter(d.store.monitors()[0])
    with pytest.raises(Unavailable):
        meter.reserve("screen", "fake", policy.USD)

    async def not_billable():
        return set()

    async def models():
        return [{"id": "gpt-6.3-astra", "provider": "openai", "metered": False}]

    async def base():
        return "http://127.0.0.1:50000"

    channel = SimpleNamespace(subscription_providers=not_billable, models=models, ensure=base)
    monkeypatch.setattr(d.app.llm, "opencodex", channel, raising=False)
    with pytest.raises(Unavailable):
        await meter.subscription(event_monitor.Leads, task="event_search", user="US CPI", research=True)
    assert not d.store.event_spending(str(market_day()))


async def settle():
    for _ in range(8):
        await asyncio.sleep(0)


class Tape:
    """One stock's trades and quotes against a clock of their own, from 13:00 on a day of trading that
    another one follows."""

    def __init__(self, discovery, monkeypatch):
        self.d = discovery
        day = market_day() + timedelta(days=1)
        while day.weekday() > 3:
            day += timedelta(days=1)
        self.now = datetime.combine(day, time(13), MARKET_TZ)
        self.book = {}
        self.asked = []
        monkeypatch.setattr(event_monitor, "utcnow", lambda: self.now)
        monkeypatch.setattr(discovery.app.research.market, "quotes", self.quotes)

    async def quotes(self, symbols):
        self.asked.append(symbols)
        if self.book is None:
            raise SourceError("demo", "quotes unavailable", 503)
        return {
            s: {"bid": b, "ask": a, "quote_at": iso(self.now)}
            for s, (b, a) in self.book.items()
            if s in symbols
        }

    async def follow(self, *symbols):
        for symbol in symbols:
            self.d.store.add_watch(symbol, symbol + " Inc", None)
            add(self.d, symbol=symbol, methods=["move", "search"], query=symbol + " earnings")
        self.d._reload(self.now.timestamp())

    async def trade(self, after=20, **prices):
        self.now += timedelta(seconds=after)
        self.d.prices({s: (price, iso(self.now)) for s, price in prices.items()})
        await settle()

    async def quiet(self, times=20, after=20, **prices):
        for _ in range(times):
            await self.trade(after, **prices)

    def leads(self, symbol):
        return [
            o["title"]
            for r in self.d.store.monitors()
            if r["symbol"] == symbol
            for o in self.d.store.observations(r)
        ]


@pytest.fixture
def tape(active, monkeypatch):
    return Tape(active, monkeypatch)


# Single small prints reported away from the exchanges after the close of 21 December 2026.
@pytest.mark.parametrize(
    ("symbol", "usual", "print_"),
    [
        ("SPY", 731.20, 704.4734),
        ("SPY", 731.40, 681.7173),
        ("GLD", 331.40, 308.4854),
        ("GOOG", 286.00, 273.1146),
        ("QQQ", 676.78, 653.509),
    ],
)
@pytest.mark.parametrize("quoted", [True, False])
async def test_one_print_far_from_its_market_is_no_move(tape, told, symbol, usual, print_, quoted):
    await tape.follow(symbol)
    tape.book = {symbol: (usual - 0.05, usual + 0.05)} if quoted else None
    await tape.quiet(**{symbol: usual})
    assert not tape.asked
    await tape.trade(3, **{symbol: print_})
    assert len(tape.asked) == 1
    await tape.trade(3, **{symbol: usual})
    # Struck from the tape as well: nothing later is measured against it.
    await tape.quiet(**{symbol: usual + 0.02})
    assert not tape.leads(symbol) and not tape.d._burst and not told
    assert len(tape.asked) == 1


@pytest.mark.parametrize("quoted", [True, False])
async def test_a_crash_is_a_lead_at_once_with_quotes_and_at_the_next_trade_without(tape, told, quoted):
    await tape.follow("EXM")
    tape.book = {"EXM": (91.9, 92.1), "SPY": (499.9, 500.1)} if quoted else None
    await tape.quiet(EXM=100, SPY=500)
    await tape.trade(1, EXM=92)
    assert len(tape.leads("EXM")) == int(quoted)
    await tape.trade(2, EXM=91.8, SPY=500)
    (lead,) = tape.leads("EXM")
    assert "-8." in lead and tape.d._burst and not told
    await tape.quiet(EXM=91.5, SPY=500)  # one wave is one lead
    assert len(tape.leads("EXM")) == 1


async def test_a_jump_the_book_does_not_settle_waits_for_a_trade_that_keeps_it(tape):
    await tape.follow("EXM")
    tape.book = {"EXM": (96, 101)}  # a wide book, one side beyond the threshold and one short of it
    await tape.quiet(EXM=100)
    await tape.trade(2, EXM=94)
    assert not tape.leads("EXM")
    await tape.trade(2, EXM=99.5)
    assert not tape.leads("EXM") and not tape.d._tape.jumps
    await tape.trade(10, EXM=94)
    await tape.trade(300, EXM=94)  # too late to bear the first one out
    assert not tape.leads("EXM")


async def test_the_first_trade_after_a_halt_is_held_against_the_price_before_it(tape):
    await tape.follow("EXM")
    await tape.quiet(EXM=100)
    tape.book = {"EXM": (79.5, 80.5)}
    await tape.trade(1500, EXM=80)
    (lead,) = tape.leads("EXM")
    assert "25" in lead and "-20.00" in lead and tape.d._burst


async def test_a_split_overnight_is_neither_a_move_nor_a_volume_surge(tape):
    await tape.follow("EXM")
    await tape.quiet(EXM=1000)
    tape.book = {"EXM": (99.9, 100.1)}
    await tape.trade(22 * 3600, EXM=100)
    await tape.quiet(EXM=100)
    quote = {"price": 100, "as_of": iso(tape.now), "change_pct": -90}
    tape.d.app.research.quote = lambda symbol: quote
    market = {"liquidity": {"volume_ratio": 9.8}}
    tape.d.market("EXM", market)
    assert not tape.leads("EXM") and not tape.asked
    quote["change_pct"] = -4
    for ratio in (9.8, 10.4):
        market["liquidity"]["volume_ratio"] = ratio
        tape.d.market("EXM", market)
    assert len(tape.leads("EXM")) == 1


async def test_a_move_of_the_whole_market_is_kept_without_lookups(tape, told):
    await tape.follow("EXM")
    tape.book = {"EXM": (95.9, 96.1), "SPY": (479.5, 480.5)}
    await tape.quiet(EXM=100, SPY=500)
    await tape.trade(1, EXM=96, SPY=480)
    assert len(tape.leads("EXM")) == 1 and not tape.d._burst and not told


@pytest.fixture
def reader(active, monkeypatch):
    """The fast reader, and the headlines it was asked about."""
    asked = []

    def answer(verdict, sure=True):
        async def ask(use, state, questions, *, reserve):
            asked.append(state["title"])
            assert reserve("liquid/d1.3-ultra", 100)
            p = 0.95 if sure else 0.6
            return Asked({q: Choice(verdict, p, p, {}) for q in questions}, 150, "liquid/d1.3-ultra", 120)

        monkeypatch.setattr(active.app.jev, "ask", ask)
        return asked

    return answer


def headline(title, key="1", minutes=1):
    at = iso(utcnow() - timedelta(minutes=minutes))
    return event_monitor.Document("rss", "Google News", key, title, "https://news.example.test/" + key, at)


def since_an_hour(discovery):
    discovery.store.execute("UPDATE event_monitors SET changed_at=?", (iso(utcnow() - timedelta(hours=1)),))


@pytest.mark.parametrize(
    ("title", "verdict", "sure", "lead"),
    [
        ("EXM earnings beat estimates as orders jump", "yes", True, True),
        ("EXM earnings preview: what to expect", "no", True, False),
        ("EXM opens a plant in Ohio", "yes", True, True),
        ("EXM opens a plant in Ohio", "no", False, False),
        ("EXM earnings call moved, people say", "no", False, True),
    ],
)
async def test_search_headlines_are_read_once_and_the_unrelated_only_counted(
    active, monkeypatch, reader, told, title, verdict, sure, lead
):
    d = active
    d.store.add_watch("EXM", "Example Inc", None)
    add(d, methods=["news", "quick", "search"])
    since_an_hour(d)
    asked = reader(verdict, sure)

    async def search(q):
        return [{"title": title, "published_at": iso(at), "url": "https://news.example.test/1"}]

    at = utcnow() - timedelta(minutes=1)
    monkeypatch.setattr(d.app.rss, "event_search", search)
    d._reload(utcnow().timestamp())
    (row,) = d._rows.values()
    for _ in range(2):  # the same result comes back with every search
        await d._poll(("search", d._scope("search", row["spec"])), [row], 900, False)
    assert asked == [title]
    assert len(d.store.observations(row)) == int(lead)
    summary = d.summary()
    assert summary["filtered"] == int(not lead) and summary["calls"] == 1
    await settle()
    assert told == ([("EXM", title + LATER)] if verdict == "yes" else [])  # the reader added this one


async def test_a_headline_on_a_plan_event_is_kept_without_an_alert(active, reader, told):
    d = active
    point = asking(None, "事件披露", "有没有公告？", "卖出", "继续", id="e1")
    d.app.settings.update({"jev": {"enabled": False}, "analysis": {"web_research": False}})
    await a_live_plan(d.app, checkpoints=[point])
    d.app.settings.update({"jev": {"enabled": True}})
    told.clear()
    d.register()
    since_an_hour(d)
    reader("yes")
    d._reload(utcnow().timestamp())
    (row,) = d._rows.values()
    article = {"title": "NVIDIA announces a disclosure", "symbols": ["NVDA"], "source": "moomoo"}
    await d._screen_one(article | {"published_at": iso(utcnow())}, [row])
    await settle()
    assert row["advisory_id"] and len(d.store.observations(row)) == 1 and not told


async def test_headlines_need_their_own_words_when_the_reader_cannot_answer(active, told):
    d = active
    d.store.add_watch("EXM", "Example Inc", None)
    d.app.settings.update({"events": {"paid": False}})
    add(d, methods=["news", "quick", "search"], what="EXM antitrust ruling", query="EXM antitrust")
    since_an_hour(d)
    d._reload(utcnow().timestamp())
    (row,) = d._rows.values()
    titles = [
        "EXM antitrust case decided",
        "EXM shares slip 1.4%",
        "EXM (EXM) Stock Down 3% - Should You Sell?",
    ]
    await d._report("search", [row], [headline(title, str(n)) for n, title in enumerate(titles)], 900)
    assert [o["title"] for o in d.store.observations(row)] == ["EXM antitrust case decided"]
    assert d.summary()["filtered"] == 2 and not told


async def test_a_topic_the_reader_added_is_told_of_once_when_confirmed(active, reader, told):
    d = active
    add(d, symbol="", what="CPI release", methods=["news", "quick", "search"], query="US CPI BLS")
    since_an_hour(d)
    reader("yes")
    d._reload(utcnow().timestamp())
    (row,) = d._rows.values()
    for n in range(3):
        await d._report("search", [row], [headline(f"US CPI rises, report {n}", str(n))], 900)
    await settle()
    assert told == [("", "US CPI rises, report 0" + LATER)] and len(d.store.observations(row)) == 3


@pytest.mark.parametrize("found", ["a topic", "a halt"])
async def test_an_alert_is_on_file_with_the_finding_that_called_for_it(active, reader, monkeypatch, found):
    """It is said once, so what is lost between the two is never said."""
    d = active
    add(d, methods=["news", "quick", "search", "halt"])
    since_an_hour(d)
    reader("yes")
    d.app.research.working = [{"symbol": "EXM"}]
    d._reload(utcnow().timestamp())
    (row,) = d._rows.values()
    at = iso(utcnow() - timedelta(seconds=30))
    halt = event_monitor.Document("halt", "EXM", f"EXM:{at}:T1", "EXM trading halt · T1", "", at)
    method, doc = ("halt", halt) if found == "a halt" else ("search", headline("EXM earnings beat estimates"))
    add_alert = d.store.add_alert

    def full(record):
        raise sqlite3.OperationalError("database or disk is full")

    # The service stops before any task it has just begun gets its turn.
    monkeypatch.setattr(d.app, "_spawn", lambda work: work.close())
    monkeypatch.setattr(d.store, "add_alert", full)
    with pytest.raises(sqlite3.OperationalError):
        await d._report(method, [row], [doc], 900)
    assert not d.store.observations(row) and not d.store.alerts()
    monkeypatch.setattr(d.store, "add_alert", add_alert)
    await d._report(method, [row], [doc], 900)
    assert len(d.store.observations(row)) == len(d.store.alerts()) == 1


def release_page(url, title, body="", published=""):
    """A public page as the page reader hands it over."""
    stamp = f'<meta property="article:published_time" content="{published}">' if published else ""
    text = (
        f"<html><head><title>{title}</title>{stamp}</head><body><h1>{title}</h1><p>{body}</p></body></html>"
    )
    return Page(url, text, False)


async def test_an_original_that_answers_several_topics_is_told_once(active, monkeypatch, told):
    d = active
    for symbol in ("EXM", "ABC"):
        d.store.add_watch(symbol, symbol + " Inc", None)
        add(d, symbol=symbol, what="BIS export controls", methods=["agency"])
        add(d, symbol=symbol, what="BIS licence rule", methods=["agency"])
    d._reload(utcnow().timestamp())

    async def page(url):
        return release_page(url, "Commerce Tightens Controls: " + url.rsplit("/", 1)[-1], "Effective today.")

    monkeypatch.setattr(d.sources, "_page", page)

    async def report(*keys):
        docs = [
            event_monitor.Document("BIS", "BIS", k, k, "https://www.bis.gov/press-release/" + k, "")
            for k in keys
        ]
        await d._report("agency", d.store.monitors(), docs, 120)
        await settle()

    await report()
    assert not told  # what the list held before is the start of the watch
    await report("new-rule")
    ((_, body),) = told
    assert body == "Commerce Tightens Controls: new-rule" + LATER  # as the release itself is headed
    await report("new-rule", "second-rule")
    assert len(told) == 1 and all(len(d.store.observations(r)) == 2 for r in d.store.monitors())


async def test_a_limit_is_named_with_the_move_that_met_it_and_told_nobody(tape, monkeypatch, told):
    d = tape.d
    monkeypatch.setattr(event_monitor, "market_day", lambda moment=None: market_day(moment or tape.now))
    d.app.settings.update({"events": {"native_search": True}})
    d.store.add_watch("EXM", "Example Inc", None)
    add(d, methods=["move", "deep"])
    (row,) = d.store.monitors()
    for _ in range(12):
        d._meter(row).reserve("burst", "event_search", 0, max_calls=12)

    async def used_up(meter, *args, **kwargs):
        meter.reserve("burst", "event_search", 0, max_calls=12)

    monkeypatch.setattr(event_monitor.Meter, "subscription", used_up)
    d._reload(tape.now.timestamp())
    tape.book = {"EXM": (91.9, 92.1)}
    await tape.quiet(EXM=100)
    await tape.trade(1, EXM=92)
    await settle()
    (item,) = d.summary()["items"]
    assert item["health"]["deep"]["status"] == "limited" and "12" in item["health"]["deep"]["detail"]
    (lead,) = d.store.findings("")
    assert lead["source"] == "move" and lead["result"] == "" and "12" in lead["note"] and not told
    # The limit is over with its day, before the source is asked again.
    tape.now += timedelta(days=1)
    assert "deep" not in d.show(d.store.monitor(row["id"]))["health"]


async def test_a_refused_charge_says_which_limit_it_met(active):
    d = active
    d.store.add_watch("EXM", "Example Inc", None)
    add(d)
    d.store.execute("UPDATE event_monitors SET spec=json_set(spec,'$.recipe.daily_cents',100)")
    meter = d._meter(d.store.monitors()[0])
    key = meter.reserve("burst", "brave", policy.USD // 100, receipt="same")
    assert key == "same"
    with pytest.raises(Repeated):
        meter.reserve("burst", "brave", policy.USD // 100, receipt="same")
    for category, amount, words in [
        ("burst", 6 * policy.USD, "5.00"),
        ("burst", 2 * policy.USD, "1.00"),
        ("screen", 4 * policy.USD // 5, "0.50"),
    ]:
        with pytest.raises(Unavailable) as refused:
            meter.reserve(category, "brave", amount)
        assert words in str(refused.value) and not isinstance(refused.value, Repeated), refused.value


async def test_price_spike_uses_benchmark_and_cooldown_and_schedules_four_lookups(active, monkeypatch):
    d = active
    d.store.add_watch("EXM", "Example Inc", None)
    d.app.settings.update({"sources": {"google_news": True}})
    first = add(d, methods=["move", "search"])
    add(d, methods=["move", "search"])
    instant = utcnow().replace(microsecond=0)
    monkeypatch.setattr(event_monitor, "utcnow", lambda: instant)
    calls = []

    async def search(q):
        calls.append(instant)
        return []

    async def quotes(symbols):
        return {s: {"bid": 107.9, "ask": 108.1, "quote_at": iso(instant)} for s in symbols if s == "EXM"}

    monkeypatch.setattr(d.app.research.market, "quotes", quotes)

    monkeypatch.setattr(d.app.rss, "event_search", search)

    async def tick():
        await d.cycle()
        for _ in range(5):
            await asyncio.sleep(0)

    await tick()
    assert len(calls) == 1

    def move(exm, spy):
        d.prices({"EXM": (exm, iso(instant)), "SPY": (spy, iso(instant))})

    for _ in range(3):
        move(100, 100)
        instant += timedelta(seconds=20)
    move(103, 103)
    await settle()
    assert not d._burst
    for _ in range(3):
        instant += timedelta(seconds=20)
        move(103, 103)
    instant += timedelta(seconds=60)
    move(108, 103)
    await settle()
    burst = instant
    assert first["id"] in d._burst
    for delta in (0, 1, 29, 30, 89, 90, 179, 180, 181, 240):
        instant = burst + timedelta(seconds=delta)
        await tick()
    assert [int((t - burst).total_seconds()) for t in calls[1:]] == [0, 30, 90, 180]
    assert len(d.summary()["items"][0]["observations"]) == 1


def test_halt_is_a_lead_only_and_resumption_is_not_a_halt():
    xml = """<rss xmlns:ndaq="urn:ndaq"><channel><item><ndaq:IssueSymbol>EXM</ndaq:IssueSymbol>
    <ndaq:HaltDate>12/18/2026</ndaq:HaltDate><ndaq:HaltTime>10:03:36</ndaq:HaltTime>
    <ndaq:ReasonCode>T1</ndaq:ReasonCode></item></channel></rss>"""
    (doc,) = halts(xml)
    assert doc.origin == "EXM" and doc.published == "2026-12-18T15:03:36Z"
    assert not halts(
        xml.replace("</item>", "<ndaq:ResumptionTradeTime>10:22:00</ndaq:ResumptionTradeTime></item>")
    )


def test_plan_hints_can_select_a_recipe_without_becoming_trade_evidence():
    from advisor.analytics import plan
    from advisor.schemas import PlanEvent

    event = {
        "id": "c1",
        "what": "EXM export controls",
        "when": "BIS",
        "at": None,
        "question": "Update?",
        "after": [],
        "outcomes": [],
        "metric": "none",
        "op": "above",
        "value": 0,
    }
    for basis in ("none", "8-K", "10-Q|2026-09-27|2026-11-06"):
        wire = basis + "~news,move,search|900|EXM BIS export controls"
        decoded = PlanEvent.model_validate(event | {"source": wire}).model_dump()
        hint = decoded["source"].pop("discovery")
        point = decoded | {"discovery": hint, "source": decoded["source"] if basis != "none" else None}
        recipe = policy.recipe_for(point, "EXM", True)
        assert recipe.methods == ["news", "move", "search"] and recipe.interval == 900
        assert (
            plan.outline(
                {"summary": "Demo", "checkpoints": [point], "entries": [], "stop": None, "targets": []}
            )["events"][0]["source"]
            == wire
        )
        point["discovery"] = "news,search|10|my password"
        assert policy.recipe_for(point, "EXM", True).interval != 10
    for private in ["my portfolio", "手机号 12345678910", "API_key ABC", "x" * 40]:
        with pytest.raises(ValueError):
            policy.clean_query(private)


@pytest.fixture
def native_search(active, monkeypatch):
    d = active
    d.app.settings.update({"events": {"native_search": True, "daily_cents": 0, "paid": False}})
    d.store.add_watch("EXM", "Example Inc", None)
    add(d, methods=["move", "deep"])
    monkeypatch.setattr(d, "_allowance", lambda row: Allowance())
    ledger = []
    billing = {"openai", "anthropic"}

    async def providers():
        return billing

    async def models():
        return [
            {"id": "gpt-6.3-astra", "provider": "openai", "metered": False},
            {"id": "anthropic/claude-opus-5-6", "provider": "anthropic", "metered": False},
        ]

    async def base():
        return "http://127.0.0.1:50000"

    channel = SimpleNamespace(subscription_providers=providers, models=models, ensure=base)
    monkeypatch.setattr(d.app.llm, "opencodex", channel, raising=False)
    monkeypatch.setattr(d.app.llm, "told", lambda task, language=True: task, raising=False)
    monkeypatch.setattr(d.app.llm, "ledger", ledger.append, raising=False)
    return d._meter(d.store.monitors()[0]), ledger, billing


async def test_triggered_subscription_only_accepts_verified_links_and_holds_daily_limit(
    native_search, monkeypatch
):
    import json

    meter, _, billing = native_search
    billing.remove("anthropic")
    model = "gpt-6.3-astra"
    seen = []
    public = "https://www.example.test/public"

    async def send(client, url, **kw):
        seen.append(url)
        data = kw["json"]
        assert url.endswith("/v1/responses") and data["tool_choice"] == "required"
        assert "max_tool_calls" not in data and data["model"] == model
        return httpx.Response(
            200,
            json={
                "model": model,
                "status": "completed",
                "output": [
                    {
                        "type": "web_search_call",
                        "status": "completed",
                        "action": {"sources": [{"url": public}]},
                    },
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps({"urls": [public, "https://forged.example.test"]}),
                            }
                        ],
                    },
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", send)

    async def ask():
        return await meter.subscription(
            event_monitor.Leads, task="event_search", user="EXM earnings", research=True
        )

    for _ in range(12):
        result, _ = await ask()
        assert result.urls == [public]
    with pytest.raises(Unavailable):
        await ask()
    summary = meter.app.discovery.summary()
    assert len(seen) == summary["subscription_calls"] == 12 and summary["remaining"] == 0


@pytest.mark.parametrize("failure", ["busy", "timeout", "connection"])
async def test_public_search_switches_once_with_separate_effort_and_two_reservations(
    native_search, monkeypatch, failure
):
    meter, ledger, _ = native_search
    meter.app.settings.update({"llm": {"fallback_efforts": {"event_search": "medium"}}})

    async def send(client, url, **kw):
        req = kw["json"]
        if not ledger:
            assert req["model"] == "gpt-6.3-astra" and req["reasoning"]["effort"] == "low"
            if failure == "timeout":
                raise httpx.ReadTimeout("timeout")
            if failure == "connection":
                raise httpx.ConnectError("connection")
            return httpx.Response(429)
        assert len(ledger) == 1 and "tool_choice" not in req
        assert req["model"] == "anthropic/claude-opus-5-6" and req["reasoning"]["effort"] == "medium"
        return httpx.Response(
            200,
            json={
                "model": req["model"],
                "status": "completed",
                "output": [
                    {
                        "type": "web_search_call",
                        "status": "completed",
                        "action": {"sources": [{"url": "https://example.test/1"}]},
                    },
                    {
                        "type": "message",
                        "content": [
                            {
                                "type": "output_text",
                                "text": '{"urls":["https://example.test/1","https://example.test/2"]}',
                            }
                        ],
                    },
                ],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    answer, receipt = await meter.subscription(
        event_monitor.Leads, task="event_search", user="EXM earnings", research=True
    )
    assert answer.urls == ["https://example.test/1"] and receipt.model == "anthropic/claude-opus-5-6"
    assert (
        ledger[1]["fallback"]
        == {
            "busy": "primary_busy",
            "timeout": "primary_timeout",
            "connection": "primary_failed",
        }[failure]
    )
    assert ledger[0]["conversation"] != ledger[1]["conversation"]
    assert meter.app.discovery.summary()["subscription_calls"] == len(ledger) == 2


@pytest.mark.parametrize(
    "case", ["disabled", "revoked", "billing", "prompt", "refusal", "invalid", "limit", "signed"]
)
async def test_no_second_request_on_invalid_search_or_signed_judgment(native_search, monkeypatch, case):
    meter, ledger, billing = native_search
    search = case != "signed"
    task = "event_search" if search else "event_judge"
    if not search:
        meter.app.settings.update({"llm": {"fallbacks": {task: "anthropic/claude-opus-5-6"}}})
    if case == "limit":
        for _ in range(11):
            meter.reserve("burst", task, 0, max_calls=12)

    async def send(client, url, **kw):
        assert not ledger and kw["json"]["model"] == "gpt-6.3-astra"
        if case == "disabled":
            meter.app.settings.update({"llm": {"fallbacks": {task: ""}}})
        if case == "revoked":
            meter.app.settings.update({"events": {"native_search": False}})
        if case == "billing":
            billing.clear()
        if case == "prompt":
            monkeypatch.setattr(meter.app.llm, "told", lambda _, language=True: "changed")
        if case == "invalid":
            return httpx.Response(200, json={"status": "completed", "model": "gpt-6.3-astra", "output": []})
        return httpx.Response(400 if case == "refusal" else 503)

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    with pytest.raises(Unavailable):
        await meter.subscription(event_monitor.Leads, task=task, user="EXM earnings", research=search)
    assert len(ledger) == 1


async def test_another_language_of_the_pages_ends_no_signature_and_no_answer_under_way(
    native_search, monkeypatch, tmp_path
):
    meter, ledger, _ = native_search
    app, asked = meter.app, []
    monkeypatch.setattr(app.llm, "told", LLM(DEFAULTS["llm"], tmp_path).told)
    signed = event_meter.model_binding(app, media=True)
    assert set(signed) == {"event_criteria", "event_review", "event_corroboration"}

    async def send(client, url, **kw):
        asked.append(str(kw["json"]))
        app.apply_settings({"reader": {"language": "en"}})  # while the answer is being written
        written = [{"type": "output_text", "text": '{"urls":[]}'}]
        return httpx.Response(
            200,
            json={
                "model": "gpt-6.3-astra",
                "status": "completed",
                "output": [{"type": "message", "content": written}],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    for language in ("Simplified Chinese", "English"):
        answer, _ = await meter.subscription(event_monitor.Leads, task="event_criteria", user="EXM")
        assert answer.urls == [] and f"meant for the reader in {language}" in asked[-1]
    assert [row["state"] for row in ledger] == ["ok", "ok"] and wording.language() == "en"
    assert event_meter.model_binding(app, media=True) == signed
    # What it is told to judge by is still what was signed: another prompt is another binding.
    monkeypatch.setattr(app.llm, "told", lambda task, language=True: "changed")
    assert event_meter.model_binding(app, media=True) != signed


@pytest.mark.parametrize("free_first", [False, True])
async def test_only_the_short_interval_pays_and_a_free_monitor_keeps_rss_after_restart(
    active, monkeypatch, free_first
):
    d = active
    # Force both orderings of separate routes sharing the same public query and deadline.
    instant = utcnow()
    monkeypatch.setattr(event_monitor, "utcnow", lambda: instant)
    sequence = iter([1, 2, 0 if free_first else 3])
    monkeypatch.setattr(event_monitor, "uuid4", lambda: SimpleNamespace(hex=f"{next(sequence):032x}"))
    d.app.settings.update({"events": {"brave_api_key": "not-a-key"}})

    def monitor(interval, limit):
        return d.save(
            policy.MonitorRequest(
                what="News",
                recipe=policy.Recipe(
                    methods=["search"], query="EXM licence", interval=interval, daily_cents=limit
                ),
            )
        )

    normal = monitor(1800, 50)
    quick = monitor(60, 50)
    free = monitor(900, 0)
    hits = []

    async def rss(q):
        hits.append("rss")
        return []

    async def paid(client, url, **kw):
        hits.append("brave")
        return httpx.Response(200, json={"web": {"results": []}})

    monkeypatch.setattr(httpx.AsyncClient, "get", paid)
    monkeypatch.setattr(d.app.rss, "event_search", rss)

    async def check():
        await d.cycle()
        for _ in range(6):
            await asyncio.sleep(0)

    await check()
    assert sorted(hits) == ["brave", "rss"]
    items = {r["id"]: r for r in d.summary()["items"]}
    assert items[quick["id"]]["spent_or_held"] == 0.005
    for item in (normal, free):
        assert items[item["id"]]["spent_or_held"] == 0
    d = event_monitor.Discovery(d.app)
    await check()
    assert len(hits) == 2
    assert d.summary()["spent"] == 0.005 and d.summary()["calls"] == 1


async def test_discovery_shares_sec_directory_but_does_not_cache_signed_reads(active, monkeypatch):
    d = active
    calls = []
    now = utcnow()
    spec = {"issuer": "EXM", "cik": "123"}

    async def filings(cik):
        calls.append("directory")
        await asyncio.sleep(0)
        return [
            {
                "form": "8-K",
                "accessionNumber": "0000000123-26-111111",
                "acceptanceDateTime": iso(now),
                "primaryDocument": "original.htm",
            }
        ]

    async def read(cik, row, *, agreements):
        calls.append("pages")
        return [{"kind": "EX-99.1", "url": "https://www.sec.gov/Archives/example.htm", "text": "A release"}]

    monkeypatch.setattr(d.sources.sec, "event_rows", filings)
    monkeypatch.setattr(d.sources.sec, "review_documents", read)
    docs = await asyncio.gather(*(d.sources.notices(k, spec, now) for k in ["sec", "exhibit"]))
    assert all(docs)
    assert await d.sources.notices("exhibit", spec, now)
    assert calls == ["directory", "pages"]
    await d.sources.evidence(spec | {"form": policy.EXHIBIT, "due": "2099-01-01"}, now)
    assert calls == ["directory", "pages", "directory"]


async def test_initial_public_directory_is_silent_only_new_items_raise_leads(active, monkeypatch):
    d = active
    m = add(d, methods=["agency"], what="BIS export controls")

    async def unreadable(url):
        raise SourceError("bis", "unavailable", 503)

    monkeypatch.setattr(d.sources, "_page", unreadable)

    def doc(key):
        return event_monitor.Document("BIS", "BIS", key, key, "https://www.bis.gov/press-release/" + key, "")

    for keys, n in [("abc", 0), ("cba", 0), ("ab", 0), ("dac", 2)]:
        row = d.store.monitor(m["id"])
        await d._report("agency", [row], [doc(k) for k in keys], 120)
        assert len(d.store.observations(row)) == n
    assert not d.store.event_watches()
    await settle()
