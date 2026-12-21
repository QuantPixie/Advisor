"""Public discovery, scheduling and marginal costs. No external credentials or connected providers."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
from test_service import a_live_plan, asking, config, engine  # noqa: F401

from advisor import event_monitor
from advisor import event_policy as policy
from advisor.api import create_app
from advisor.event_meter import Unavailable
from advisor.event_sources import halts
from advisor.jev import Asked, Choice
from advisor.store import Store
from advisor.util import iso, market_day, utcnow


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


@pytest.fixture
def active(engine, monkeypatch):  # noqa: F811
    monkeypatch.setattr(engine, "config", SimpleNamespace(demo=False))
    engine.settings.update(
        {
            "events": {"enabled": True, "paid": True},
            "sources": {"google_news": True},
            "analysis": {"web_research": True},
            "jev": {"enabled": True, "provider": "liquid", "liquid_api_key": "fake"},
        }
    )

    async def alert(**kw):
        assert kw["level"] == "notice"

    monkeypatch.setattr(engine, "raise_alert", alert)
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

    monkeypatch.setattr(d.app.rss, "event_search", search)

    async def tick():
        await d.cycle()
        for _ in range(5):
            await asyncio.sleep(0)

    await tick()
    assert len(calls) == 1

    def move(exm, spy):
        d.prices({"EXM": (exm, iso(instant)), "SPY": (spy, iso(instant))})

    move(100, 100)
    instant += timedelta(seconds=60)
    move(103, 103)
    assert not d._burst
    instant += timedelta(seconds=60)
    move(108, 103)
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
    add(d, methods=["news", "deep"])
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
    monkeypatch.setattr(d.app.llm, "told", lambda task: task, raising=False)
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
            monkeypatch.setattr(meter.app.llm, "told", lambda _: "changed")
        if case == "invalid":
            return httpx.Response(200, json={"status": "completed", "model": "gpt-6.3-astra", "output": []})
        return httpx.Response(400 if case == "refusal" else 503)

    monkeypatch.setattr(httpx.AsyncClient, "post", send)
    with pytest.raises(Unavailable):
        await meter.subscription(event_monitor.Leads, task=task, user="EXM earnings", research=search)
    assert len(ledger) == 1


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


async def test_initial_public_directory_is_silent_only_new_items_raise_leads(active):
    d = active
    m = add(d, methods=["agency"], what="BIS export controls")

    def doc(key):
        return event_monitor.Document("BIS", "BIS", key, key, "https://www.bis.gov/press-release/" + key, "")

    for keys, n in [("abc", 0), ("cba", 0), ("ab", 0), ("dac", 2)]:
        row = d.store.monitor(m["id"])
        d._report(row, "agency", [doc(k) for k in keys], 120)
        assert len(d.store.observations(row)) == n
    assert not d.store.event_watches()
    await asyncio.sleep(0)
