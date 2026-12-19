"""What goes on around a stock is fetched apart from the stock itself, and named by the reader."""

import asyncio
import json
from datetime import date, timedelta

import httpx
import pytest
from conftest import article
from test_service import engine as engine
from test_service import settle

from advisor.analytics.peers import MARKET_ETFS
from advisor.api import create_app
from advisor.research import BENCHMARK
from advisor.sources import SourceError
from advisor.sources.demo import DemoMarket
from advisor.util import iso, market_day, parse_iso, utcnow

PROFILE = {"sic": "3674"}


async def test_a_stock_is_set_beside_the_peers_the_reader_named_its_sector_and_the_market(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    asked: list[list[str]] = []
    real = engine.research.market.daily_bars

    async def counted(symbols, start):
        asked.append(sorted(symbols))
        return await real(symbols, start)

    engine.research.market.daily_bars = counted
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    # The stock and the benchmark come with the watchlist's own history; the rest in one request of their
    # own, two years deep, and on the next look nothing is asked for at all.
    assert asked == [
        sorted({"NVDA", BENCHMARK}),
        sorted({"AMD", "AVGO", "MU", "TSM", "SMH", *MARKET_ETFS} - {BENCHMARK}),
    ]
    assert setting["peers"]["symbols"] == ["AMD", "AVGO", "MU", "TSM"] and setting["peers"]["counted"] == 4
    assert setting["peers"]["above_ma50"]["of"] == 4 and setting["peers"]["excess_pct"]["1m"] is not None
    assert setting["sector"]["symbol"] == "SMH" and setting["sector"]["chosen_by"] == "rule"
    assert [index["symbol"] for index in setting["market"]["indexes"]] == ["SPY", "QQQ", "IWM"]
    assert "credit_vs_treasuries_pct" in setting["market"]
    # Every figure rests on sessions that are over: nothing dated today is among them.
    assert setting["as_of"] < market_day().isoformat() and setting["day"]["live"] is False
    assert setting["day"]["as_of"] == setting["as_of"] and setting["day"]["peers_same_way"]["of"] == 4
    await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    assert len(asked) == 2
    # The market loop keeps it so: after a restart it fetches the peers, the sector fund last matched and
    # the market's funds with the watchlist, and a page opened afterwards asks the source for nothing.
    engine.research._reference.clear()
    engine.research._history.clear()
    engine.store.execute("DELETE FROM cache")
    asked.clear()
    await engine._market_cycle()
    await engine._beside  # fetched off to one side of the round, which does not wait for it
    fetched = {symbol for request in asked for symbol in request}
    assert {"AMD", "AVGO", "MU", "TSM", "SMH", *MARKET_ETFS} <= fetched
    asked.clear()
    await engine._market_cycle()  # and on the rounds after it, nothing: it is all of today
    await engine._beside
    await engine.stock("NVDA")
    assert asked == []

    # For an analysis today's move is set beside today's: one request for the prices of the rest.
    priced: list[list[str]] = []
    quotes = engine.research.market.quotes

    async def asked_for(symbols):
        priced.append(sorted(symbols))
        return await quotes(symbols)

    engine.research.market.quotes = asked_for
    await engine.research.refresh_quotes(["NVDA"])
    priced.clear()
    live = await engine.research.setting(engine.store.watch("NVDA"), PROFILE, live=True)
    assert priced == [["AMD", "AVGO", "MU", "SMH", "TSM"]] and live["day"]["live"] is True
    assert live["day"]["own_pct"] == round(engine.research.quote("NVDA")["change_pct"], 1)

    # The reader's own choice of fund stands over the rule's, and the snapshot carries the whole of it.
    engine.store.update_watch("NVDA", {"sector_etf": "SOXX"})
    snapshot = await engine.research.snapshot(engine.store.watch("NVDA"))
    assert snapshot["setting"]["sector"] == snapshot["setting"]["sector"] | {
        "symbol": "SOXX",
        "chosen_by": "reader",
    }
    assert (await engine.research.snapshot(engine.store.watch("NVDA"), options=False))["setting"] is None


async def test_a_ticker_nobody_knows_costs_neither_the_other_peers_nor_the_stock_its_bars(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "NOSUCH", "MU", "TSM"]})
    await engine.research.warm(["NVDA"])
    real = engine.research.market.daily_bars
    asked: list[list[str]] = []

    async def picky(symbols, start):
        asked.append(sorted(symbols))
        if "NOSUCH" in symbols:
            raise SourceError("alpaca", "invalid symbol", 400)
        return await real(symbols, start)

    engine.research.market.daily_bars = picky
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    # Turned down as a whole, then each alone: three are counted, the fourth is said to be missing.
    assert len(asked[0]) > 1 and all(len(one) == 1 for one in asked[1:])
    assert setting["peers"]["counted"] == 3 and setting["peers"]["missing"] == ["NOSUCH"]
    assert "reference" not in engine.research.errors
    asked.clear()
    await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    assert asked == []  # not asked about again for an hour, and never as often as a stock is

    # The source failing outright for what is compared with leaves the stocks' own bars alone.
    async def down(symbols, start):
        raise SourceError("alpaca", "bad gateway", 502)

    engine.store.add_watch("TSLA", "Tesla", None)
    engine.store.update_watch("TSLA", {"peers": ["F", "GM", "RIVN"], "sector_etf": "CARZ"})
    await engine.research.warm(["TSLA"])
    engine.research.market.daily_bars = down
    alone = await engine.research.setting(engine.store.watch("TSLA"), {"sic": "3711"})
    assert alone["peers"]["counted"] == 0 and alone["peers"]["missing"] == ["F", "GM", "RIVN"]
    assert alone["sector"] is None and alone["sector_missing"] == "CARZ" and alone["day"]["shared"] is None
    assert "reference" in engine.research.errors and "bars" not in engine.research.errors
    assert engine.research._retry_bars_at == 0.0 and len(await engine.research.bars("TSLA")) > 200


async def test_a_peer_with_no_bar_on_the_stocks_last_day_is_not_counted_at_an_older_close(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    real = engine.research.market.daily_bars

    async def halted(symbols, start):
        """MU did not trade on the last finished session, and the sector fund's bars stop a week short."""
        bars = await real(symbols, start)
        today = market_day().isoformat()
        for symbol, short in (("MU", 1), ("SMH", 5)):
            if symbol in bars:
                over = [bar for bar in bars[symbol] if bar[0] < today]
                bars[symbol] = over[:-short]
        return bars

    engine.research.market.daily_bars = halted
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    # Left out and said to be: three companies are counted, each as of the stock's own last session.
    assert setting["peers"]["counted"] == 3 and setting["peers"]["missing"] == ["MU"]
    assert setting["peers"]["above_ma50"]["of"] == 3
    assert setting["sector"] is None and setting["sector_missing"] == "SMH"
    # The day's move is set beside the same day's and no other: MU's last move was another day's.
    assert setting["day"]["as_of"] == setting["as_of"] and setting["day"]["peers_same_way"]["of"] == 3
    assert setting["day"]["sector_pct"] is None
    # The market's last finished session is said beside the stock's own, which here is the same.
    assert setting["last_session"] == setting["as_of"] and engine.research.current(setting)

    # Today's move is set beside today's likewise. A price last read on another day - a peer that
    # has not traded, a stream that fell silent - carries that day's move, however alike it looks.
    quotes = engine.research.market.quotes

    async def one_of_yesterday(symbols):
        found = await quotes(symbols)
        found.pop("SMH", None)  # the sector's live quote is also unavailable
        if "TSM" in found:
            before = iso(parse_iso(found["TSM"]["as_of"]) - timedelta(days=1))
            found["TSM"] = found["TSM"] | {"as_of": before}
        if "AVGO" in found:  # and one the source gave without its time: of no day anyone can name
            found["AVGO"] = found["AVGO"] | {"as_of": None}
        return found

    engine.research.market.quotes = one_of_yesterday
    await engine.research.refresh_quotes(["NVDA"])
    live = await engine.research.setting(engine.store.watch("NVDA"), PROFILE, live=True)
    today = market_day(parse_iso(engine.research.quote("NVDA")["as_of"])).isoformat()
    assert live["day"]["live"] is True and live["day"]["as_of"] == today
    # AMD, and MU, which trades today: TSM's price is yesterday's, AVGO's of no day. Two are no group.
    assert live["day"]["sector_pct"] is None and live["day"]["peers_same_way"] is None
    assert live["day"]["shared"] is None
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM", "QCOM"]})
    live = await engine.research.setting(engine.store.watch("NVDA"), PROFILE, live=True)
    assert live["day"]["peers_same_way"]["of"] == 3


async def test_a_stock_that_sat_the_last_session_out_is_shown_with_its_date_and_not_read_as_current(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    real = engine.research.market.daily_bars

    async def sat_out(symbols, start):
        bars = await real(symbols, start)
        today = market_day().isoformat()
        if "NVDA" in bars:  # the market traded on the last finished session, and it did not
            bars["NVDA"] = [bar for bar in bars["NVDA"] if bar[0] < today][:-1]
        return bars

    engine.research.market.daily_bars = sat_out
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    # Everything is set beside it as of its own last day, which is said - and is not the market's last.
    assert setting["as_of"] < setting["last_session"] == setting["market"]["as_of"]
    assert setting["peers"]["counted"] == 4 and setting["day"]["as_of"] == setting["as_of"]
    assert engine.research.current(setting) is False and engine.research.current(None) is False


async def test_a_series_kept_from_an_earlier_day_is_not_read_for_the_bar_it_was_fetched_on(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    last, today = setting["as_of"], market_day().isoformat()
    assert (
        setting["peers"]["counted"] == 4 and setting["fetched"] == today and engine.research.current(setting)
    )

    def kept_since(day: str, series: list[list]) -> tuple[str, list[list]]:
        """A series as it was read on ``day``, mid-session: its bar of that day far from where it closed."""
        return day, [*[bar for bar in series if bar[0] < day], [day, 1.0, 1.0, 1.0, 1.0, 10]]

    async def down(symbols, start):
        raise SourceError("demo", "bad gateway", 502)

    # The source has not answered for AMD since the stock's last session: what is kept of it was read
    # on that very day, while the day's bar was still being made. That bar is no close, and AMD is left
    # out for the day - not counted at whatever price it happened to be read at.
    engine.research._reference["AMD"] = kept_since(last, engine.research._reference["AMD"][1])
    engine.research.market.daily_bars = down
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    assert setting["peers"]["missing"] == ["AMD"] and setting["peers"]["counted"] == 3
    assert setting["as_of"] == last and engine.research.current(setting)  # the stock's own are of today

    # Nor has it answered for the stock and the benchmark: everything is of an older day, alike, and
    # is shown with its date - and none of it is read as how things stand.
    for symbol in ("NVDA", BENCHMARK):
        engine.research._history[symbol] = kept_since(last, engine.research._history[symbol][1])
    setting = await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    assert setting["as_of"] == setting["last_session"] < last and setting["fetched"] == last
    assert engine.research.current(setting) is False


async def test_a_source_replaced_while_it_was_asked_leaves_nothing_of_its_failure_behind(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    old, asked, answer = engine.research.market, asyncio.Event(), asyncio.Event()
    real = old.daily_bars

    async def failing(symbols, start):
        if "AMD" in symbols:
            asked.set()
            await answer.wait()
            raise SourceError("demo", "bad gateway", 502)
        return await real(symbols, start)

    old.daily_bars = failing
    looking = asyncio.create_task(engine.research.setting(engine.store.watch("NVDA"), PROFILE))
    await asyncio.wait_for(asked.wait(), timeout=5)
    replacement = DemoMarket()
    engine.research.use(replacement)  # the reader connects another market source meanwhile
    # Whoever asks the new source now takes a turn behind the request still out, not beside it.
    again = asyncio.create_task(engine.research.setting(engine.store.watch("NVDA"), PROFILE))
    await asyncio.sleep(0.01)
    assert not again.done()
    answer.set()
    await asyncio.wait_for(looking, timeout=5)
    # The old source's failure is nothing to the one in use: no error is noted, nothing is put off.
    assert "reference" not in engine.research.errors and engine.research._retry_reference_at == 0.0
    setting = await asyncio.wait_for(again, timeout=5)
    assert setting["peers"]["counted"] == 4 and engine.research.market is replacement

    # The same of the day's prices: asked of a source that is replaced before it fails, they come to
    # nothing - neither the prices the old source had given nor its failure are the new one's.
    await engine.research.refresh_quotes(["NVDA"])
    asked.clear()
    answer.clear()

    async def no_prices(symbols):
        asked.set()
        await answer.wait()
        raise SourceError("demo", "bad gateway", 503)

    replacement.quotes = no_prices
    pricing = asyncio.create_task(engine.research.reference_quotes(["NVDA", "AMD"]))
    await asyncio.wait_for(asked.wait(), timeout=5)
    engine.research.use(DemoMarket())
    answer.set()
    assert await asyncio.wait_for(pricing, timeout=5) == {} and "reference" not in engine.research.errors


async def test_a_round_of_the_market_loop_does_not_wait_for_what_the_watchlist_is_compared_with(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    real, held, waiting = engine.research.market.daily_bars, asyncio.Event(), asyncio.Event()
    asked: list[list[str]] = []

    async def slow(symbols, start):
        asked.append(sorted(symbols))
        if "AMD" in symbols:  # a source that takes its time over the peers, as one read ticker by ticker may
            waiting.set()
            await held.wait()
        return await real(symbols, start)

    engine.research.market.daily_bars = slow
    await asyncio.wait_for(engine._market_cycle(), timeout=5)
    # The round is over - prices read, the plans looked at - while the peers' bars are still on their way.
    await asyncio.wait_for(waiting.wait(), timeout=5)
    assert engine._last_poll["market"] and engine.research.quote("NVDA") and not engine._beside.done()
    first = engine._beside
    await asyncio.wait_for(engine._market_cycle(), timeout=5)
    assert engine._beside is first  # one run at a time: the next round does not start another
    # A page opened meanwhile waits its turn behind the request under way and then finds the bars
    # here: the source is asked for them once, by whoever came first.
    looking = asyncio.create_task(engine.research.setting(engine.store.watch("NVDA"), PROFILE))
    await asyncio.sleep(0.01)
    assert not looking.done()
    held.set()
    await first
    setting = await asyncio.wait_for(looking, timeout=5)
    assert setting["peers"]["counted"] == 4 and sum("AMD" in request for request in asked) == 1


async def test_an_old_move_keeps_its_story_however_much_was_written_since(engine, monkeypatch):
    """Each large move is asked about for its own hours. The library lists the newest first, so one
    request for the whole stretch, cut at any length, would say "nothing found" of the oldest moves of
    a stock much written about - which is only ever said when nothing is on file."""
    monkeypatch.setattr("advisor.analyst.MOVE_STORIES", 2)
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.execute("UPDATE watchlist SET added_at = ? WHERE symbol = 'NVDA'", ("2026-01-01T00:00:00Z",))
    told = [
        article("probe", "Regulator opens a probe into Nvidia", published_at="2026-04-21T13:10:00Z"),
        *(
            article(
                f"later-{n}", f"Nvidia story {n} of a later week", published_at=f"2026-05-0{n + 1}T15:00:00Z"
            )
            for n in range(5)
        ),
    ]
    engine.newsroom._store_articles(told)
    engine.store.execute("UPDATE news SET importance = 80, status = 'triaged'")

    def move(day: str, previous: str) -> dict:
        return {"day": day, "previous": previous, "change_pct": -8.0, "excess_pct": -7.0, "sigmas": -4.0}

    snapshot = {
        "filings": None,
        "moves": [
            move("2026-05-07", "2026-05-06"),
            move("2026-04-21", "2026-04-20"),
            move("2026-03-10", "2026-03-09"),
        ],
    }
    newest, oldest, quiet = engine.analyst.moves(engine.store.watch("NVDA"), snapshot)
    assert newest["disclosure"] == "none_found"  # five stories that week, none in this move's own hours
    assert (oldest["disclosure"], oldest["what"]) == ("found", "Regulator opens a probe into Nvidia")
    assert quiet["disclosure"] == "none_found" and engine.analyst.moves(engine.store.watch("NVDA"), {}) == []
    # "Nothing found" takes the filings to have been looked through as well. Where the 8-Ks on file
    # begin in mid-April, nobody can say what was filed in March: not known, though news was collected.
    partial = snapshot | {"filings": {"disclosures": [], "disclosures_from": "2026-04-15T12:00:00.000Z"}}
    told = engine.analyst.moves(engine.store.watch("NVDA"), partial)
    assert [move["disclosure"] for move in told] == ["none_found", "found", "unknown"]
    # A company that files with the SEC, and the SEC did not answer: its 8-Ks were not looked through,
    # so nothing is said to have been found wanting. (One that does not file there, as above, has none.)
    registrant = engine.store.watch("NVDA") | {"cik": "0001045810"}
    told = engine.analyst.moves(registrant, snapshot)
    assert [move["disclosure"] for move in told] == ["unknown", "found", "unknown"]
    answered = snapshot | {"filings": {"disclosures": [], "disclosures_from": None}}
    told = engine.analyst.moves(registrant, answered)
    assert [move["disclosure"] for move in told] == ["none_found", "found", "none_found"]


async def test_the_reader_names_the_peers_and_only_tickers_are_taken(engine, monkeypatch):
    monkeypatch.setattr("advisor.api.Engine", lambda config: engine)
    transport = httpx.ASGITransport(app=create_app(engine.config))
    async with httpx.AsyncClient(transport=transport, base_url="http://advisor.test") as client:
        assert (await client.post("/api/watchlist", json={"symbol": "NVDA"})).status_code == 200
        uri = "/api/watchlist/NVDA"
        saved = (await client.patch(uri, json={"peers": ["amd", " AVGO ", "AMD", "nvda"]})).json()
        assert saved["peers"] == ["AMD", "AVGO"] and saved["sector_etf"] == ""
        assert (await client.patch(uri, json={"sector_etf": " smh "})).json()["sector_etf"] == "SMH"
        assert (await client.patch(uri, json={"peers": ["AMD; DROP"]})).status_code == 422
        too_many = await client.patch(uri, json={"peers": [f"P{n}" for n in range(9)]})
        assert too_many.status_code == 422 and "8" in too_many.json()["detail"]
        # A note saved on its own leaves the peers as they were, and an empty list clears them.
        kept = (await client.patch(uri, json={"note": "长期持有"})).json()
        assert kept["peers"] == ["AMD", "AVGO"] and kept["sector_etf"] == "SMH"
        assert (await client.patch(uri, json={"peers": [], "sector_etf": ""})).json()["peers"] == []
        page = (await client.get("/api/stocks/NVDA")).json()
        assert page["watch"]["peers"] == [] and page["watch"]["sector_etf"] == ""


@pytest.mark.parametrize("days", [0, 3])
async def test_what_is_compared_with_is_two_years_deep_whatever_the_stock_keeps(engine, days):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    engine.store.update_watch("NVDA", {"peers": ["AMD", "MU", "TSM"]})
    starts: dict[str, object] = {}
    real = engine.research.market.daily_bars

    async def noted(symbols, start):
        starts.update(dict.fromkeys(symbols, start))
        return await real(symbols, start)

    engine.research.market.daily_bars = noted
    await engine.research.setting(engine.store.watch("NVDA"), PROFILE)
    assert market_day() - starts["AMD"] < timedelta(days=800) < market_day() - starts["NVDA"]


def recent_company() -> dict:
    """Company facts for eleven quarters up to the last one that has ended: sales steady, cost of sales
    steady, and stock built up over the last two quarters."""
    today = market_day()
    year, quarter = today.year, (today.month - 1) // 3  # quarters of this year that have ended
    spans = []
    for back in range(11):
        index = year * 4 + quarter - 1 - back
        of_year, number = divmod(index, 4)
        first = date(of_year, number * 3 + 1, 1)
        last = date(of_year + (number == 3), (number * 3 + 3) % 12 + 1, 1) - timedelta(days=1)
        spans.append((first.isoformat(), last.isoformat()))
    spans.reverse()

    def flows(values):
        return {
            "units": {
                "USD": [
                    {"start": start, "end": end, "val": value * 1e6, "filed": end}
                    for (start, end), value in zip(spans, values, strict=True)
                ]
            }
        }

    inventory = [*[500] * 9, 700, 700]
    return {
        "facts": {
            "us-gaap": {
                "Revenues": flows([1000] * 11),
                "CostOfRevenue": flows([500] * 11),
                "NetIncomeLoss": flows([200] * 11),
                "InventoryNet": {
                    "units": {
                        "USD": [
                            {"end": end, "val": value * 1e6}
                            for (_, end), value in zip(spans, inventory, strict=True)
                        ]
                    }
                },
            }
        }
    }


async def test_the_analyst_is_given_the_wider_evidence_and_it_is_kept_when_the_reader_withholds_it(
    engine, monkeypatch
):
    results = [iso(utcnow() - timedelta(days=days, hours=3)) for days in (40, 131, 222)]

    async def facts(cik):
        return recent_company()

    async def company(symbol, cik, since, *, refresh=False):
        signals = {
            "offering_filings_90d": 0,
            "insider_sale_notices_90d": 0,
            "late_filings_90d": 0,
            "last_earnings_day": results[0][:10],
            "earnings_days": [stamp[:10] for stamp in results],
            "filing_days_8k": [stamp[:10] for stamp in results],
            "earnings_at": results,
            "disclosures": [{"at": stamp, "what": "SEC 8-K：披露经营业绩"} for stamp in results],
        }
        return {"profile": {"name": "NVIDIA CORP", "sic": "3674"}, "articles": [], "signals": signals}

    monkeypatch.setattr(engine.sec, "facts", facts)
    monkeypatch.setattr(engine.sec, "company", company)
    await engine.add_symbol("NVDA")
    engine.store.update_watch("NVDA", {"peers": ["AMD", "AVGO", "MU", "TSM"]})
    await settle(engine, "NVDA", 1)
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    given = (await settle(engine, "NVDA", 2))[0]
    material = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])

    # One section for the price action and everything set beside it, so that a statement about any of
    # it points at ``market``; the business's direction is with the fundamentals, where its levels are.
    market = material["market"]
    assert market["peers"]["symbols"] == ["AMD", "AVGO", "MU", "TSM"] and market["sector"]["symbol"] == "SMH"
    assert market["day"]["live"] is True and market["backdrop"]["indexes"][0]["symbol"] == "SPY"
    assert isinstance(market["moves"], list) and all("previous" not in move for move in market["moves"])
    assert all(move["disclosure"] in ("found", "none_found", "unknown") for move in market["moves"])
    trends = material["fundamentals"]["trends"]
    assert [entry["key"] for entry in trends["notable"]] == ["inventory_slower"] and len(
        trends["quarters"]
    ) == 6
    assert material["earnings"]["reactions"]["count"] == 3
    # What the page shows again on request is what the analyst was shown, and the brief note beside it
    # says the analyst had it.
    kept = given["context"]["evidence"]
    assert kept["market"]["peers"] == market["peers"] and kept["fundamentals"]["trends"] == trends
    wider = given["context"]["wider"]
    assert wider["given"] is True and wider["notable"][0] == {
        "key": "inventory_slower",
        "since": trends["notable"][0]["since"],
        "quarters": 2,
    }
    assert wider["sector"]["symbol"] == "SMH" and wider["peers"]["counted"] == 4 and wider["reported"]
    # Who the peers were that day is part of the note: the reader may name others the next.
    assert wider["peers"]["symbols"] == ["AMD", "AVGO", "MU", "TSM"] and wider["peers"]["missing"] == []
    assert wider["sector"]["chosen_by"] == "rule"

    # The reader withholds it: the analyst reads what it read before all this, and the note is kept anyway.
    engine.settings.update({"analysis": {"wider_evidence": False}})
    answer = engine.llm.answer

    async def switched_meanwhile(schema_model, **asked):
        # The reader switches it back on while the model is at work: what is filed still says what
        # this analyst was given, which was nothing of it.
        engine.settings.update({"analysis": {"wider_evidence": True}})
        return await answer(schema_model, **asked)

    monkeypatch.setattr(engine.llm, "answer", switched_meanwhile)
    engine.request_analysis("NVDA", trigger="manual", delay=0)
    withheld = (await settle(engine, "NVDA", 3))[0]
    monkeypatch.setattr(engine.llm, "answer", answer)
    assert engine.settings["analysis"]["wider_evidence"] is True
    plain = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
    assert "trends" not in plain["fundamentals"] and not {
        "peers",
        "sector",
        "day",
        "backdrop",
        "moves",
    } & set(plain["market"])
    assert set(plain["earnings"]) == {"last", "next_estimate", "days_until"}
    assert withheld["context"]["wider"] == wider | {
        "given": False,
        "day": withheld["context"]["wider"]["day"],
    }
    # The page shows all of it either way.
    page = await engine.stock("NVDA")
    assert page["setting"]["peers"]["counted"] == 4 and page["fundamentals"]["trends"]["notable"]
    assert page["earnings"]["reactions"]["count"] == 3 and isinstance(page["moves"], list)
