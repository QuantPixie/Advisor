import time
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from advisor.config import Config
from advisor.connections import SECRET_FIELDS, Connections, describe_providers
from advisor.research import Research, earnings_outlook
from advisor.settings import Settings
from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources.finnhub import Finnhub
from advisor.store import Store

NOW = datetime(2026, 12, 10, 17, tzinfo=UTC)


async def test_quote_with_free_key_checks_auth_and_leaves_missing_data_missing():
    stamp = int(NOW.timestamp())
    provider = describe_providers()["finnhub"]
    assert provider["broker"] is None and "finnhub_api_key" in SECRET_FIELDS

    def respond(request):
        assert request.url.path == "/api/v1/quote"
        assert request.headers["x-finnhub-token"] == "test-key" and "token" not in request.url.params
        return httpx.Response(
            200,
            json=(
                {"c": 261.74, "h": 263.31, "l": 260.68, "o": 261.07, "pc": 259.45, "t": stamp}
                if request.url.params["symbol"] == "SPY"
                else {"c": 0, "pc": 0, "t": 0}
            ),
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        market = Finnhub(http, "test-key")
        await market.check()
        quotes = await market.quotes(["SPY", "UNKNOWN"])
        assert list(quotes) == ["SPY"]
        assert quotes["SPY"]["as_of"] == "2026-12-10T17:00:00Z"
        assert quotes["SPY"]["price"] == 261.74 and quotes["SPY"]["prev_close"] == 259.45
        assert all(quotes["SPY"][key] is None for key in ("bid", "ask", "day_volume"))
        assert not execution_quotes(market) and not hasattr(market, "option_chain")
    finally:
        await http.close()


async def test_daily_candles_use_eastern_date_and_keep_valid_bars(monkeypatch):
    monkeypatch.setattr("advisor.sources.finnhub.utcnow", lambda: NOW)
    stamps = [int(datetime(2026, 12, day, 5, tzinfo=UTC).timestamp()) for day in (10, 9)]

    def respond(request):
        assert request.url.path == "/api/v1/stock/candle" and request.url.params["resolution"] == "D"
        assert request.url.params["from"] == str(stamps[1])
        return httpx.Response(
            200,
            json={
                "s": "ok",
                "t": stamps,
                "o": [11, 10],
                "h": [13, 12],
                "l": [10, 9],
                "c": [12, 11],
                "v": [40, 30],
            },
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        bars = await Finnhub(http, "test-key").daily_bars(["SPY"], date(2026, 12, 9))
        assert bars == {"SPY": [["2026-12-09", 10, 12, 9, 11, 30], ["2026-12-10", 11, 13, 10, 12, 40]]}
    finally:
        await http.close()


async def test_premium_required_surfaces_and_never_becomes_empty_chart(monkeypatch):
    monkeypatch.setattr("advisor.sources.finnhub.utcnow", lambda: NOW)
    http = Http("test", httpx.MockTransport(lambda request: httpx.Response(403, json={"error": "forbidden"})))
    try:
        with pytest.raises(SourceError) as failed:
            await Finnhub(http, "test-key").daily_bars(["SPY"], date(2026, 12, 9))
        assert failed.value.status == 403
    finally:
        await http.close()


async def test_intraday_history_uses_nonoverlapping_windows_and_folds_four_hour_bars(monkeypatch):
    monkeypatch.setattr("advisor.sources.finnhub.utcnow", lambda: NOW)
    seen = []
    first = int((NOW - timedelta(hours=4)).timestamp())

    def respond(request):
        assert request.url.params["resolution"] == "60"
        before, after = (int(request.url.params[key]) for key in ("from", "to"))
        seen.append((before, after))
        if after < first:
            return httpx.Response(200, json={"s": "no_data"})
        return httpx.Response(
            200,
            json={
                "s": "ok",
                "t": [first, first + 3600],
                "o": [11, 13],
                "h": [13, 15],
                "l": [10, 12],
                "c": [12, 14],
                "v": [40, 30],
            },
        )

    http = Http("test", httpx.MockTransport(respond))
    try:
        bars = await Finnhub(http, "test-key").bars(["SPY"], NOW - timedelta(days=30), "4h")
        assert len(seen) == 2 and seen[0][1] + 1 == seen[1][0]
        assert bars == {"SPY": [[first, 11, 15, 10, 14, 70]]}
    finally:
        await http.close()


async def test_company_news_deduplicates_companies_without_losing_attribution(monkeypatch):
    monkeypatch.setattr("advisor.sources.finnhub.utcnow", lambda: NOW)
    stamp = int(NOW.timestamp())

    def respond(request):
        assert request.url.path == "/api/v1/company-news"
        assert request.url.params["from"] == "2026-12-10"
        row = {
            "id": 20,
            "datetime": stamp,
            "headline": "Debut",
            "summary": "<p>Details</p>",
            "related": request.url.params["symbol"],
            "source": "Publisher",
            "url": "https://example.test/debut",
        }
        return httpx.Response(200, json=[row, row | {"id": 19, "datetime": stamp - 300}])

    http = Http("test", httpx.MockTransport(respond))
    try:
        rows = await Finnhub(http, "test-key").news(["MSFT", "NVDA"], NOW - timedelta(minutes=1))
        assert len(rows) == 1 and rows[0]["uid"] == "finnhub:20"
        assert rows[0]["symbols"] == ["MSFT", "NVDA"] and rows[0]["publisher"] == "Publisher"
        assert rows[0]["summary"] == "Details"
    finally:
        await http.close()


async def test_earnings_calendar_lists_coming_results_and_says_when_in_the_day():
    def respond(request):
        assert request.url.path == "/api/v1/calendar/earnings"
        assert dict(request.url.params) == {"symbol": "MU", "from": "2026-12-11", "to": "2027-06-09"}
        return httpx.Response(
            200,
            json={
                "earningsCalendar": [
                    {"date": "2027-03-16", "hour": "", "symbol": "MU", "epsActual": None},
                    {"date": "2026-12-17", "hour": "amc", "symbol": "MU", "epsEstimate": 39.4},
                    {"date": "2026-12-11", "hour": "bmo", "symbol": "MU", "epsActual": 2.1},
                    {"date": "2026-12-18", "hour": "amc", "symbol": "OTHER"},
                    {"date": "soon", "hour": "amc", "symbol": "MU"},
                ]
            },
        )

    def one_listing(request):  # Finnhub lists a company once, under one of its share classes
        assert request.url.params["symbol"] == "GOOG"
        return httpx.Response(
            200, json={"earningsCalendar": [{"date": "2027-02-02", "hour": "amc", "symbol": "GOOGL"}]}
        )

    shared = Http("test", httpx.MockTransport(one_listing))
    try:
        assert await Finnhub(shared, "test-key").earnings_dates(
            ["GOOG"], date(2026, 12, 11), date(2027, 6, 9)
        ) == {"GOOG": [{"date": "2027-02-02", "session": "after_close", "reported": False}]}
    finally:
        await shared.close()

    http = Http("test", httpx.MockTransport(respond))
    try:
        listed = await Finnhub(http, "test-key").earnings_dates(["MU"], date(2026, 12, 11), date(2027, 6, 9))
        assert listed == {
            "MU": [
                {"date": "2026-12-11", "session": "before_open", "reported": True},
                {"date": "2026-12-17", "session": "after_close", "reported": False},
                {"date": "2027-03-16", "session": None, "reported": False},
            ]
        }
    finally:
        await http.close()


def test_a_listed_date_replaces_the_estimate_and_sets_which_expiry_answers_it(monkeypatch):
    monkeypatch.setattr("advisor.research.market_day", lambda: date(2026, 12, 11))
    filings = {"earnings_days": ["2026-09-30"]}
    options = {
        "expiries": [
            {"expiry": "2026-12-18", "days": 7, "move_pct": 9.0},
            {"expiry": "2026-12-24", "days": 13, "move_pct": 11.0},
            {"expiry": "2026-12-31", "days": 20, "move_pct": 19.8},
        ]
    }
    estimated = earnings_outlook(filings, None, options)
    assert estimated == {
        "last": "2026-09-30",
        "next_estimate": "2026-12-30",
        "days_until": 19,
        "priced": {"expiry": "2026-12-31", "days": 20, "move_pct": 19.8},
    }

    def listed(day, session="after_close", **more):
        return {"source": "Finnhub", "dates": [{"date": day, "session": session, "reported": False} | more]}

    outlook = earnings_outlook(filings, None, options, listed("2026-12-17"))
    assert outlook == {
        "last": "2026-09-30",
        "next_scheduled": {"date": "2026-12-17", "session": "after_close", "source": "Finnhub"},
        "days_until": 6,
        "priced": {"expiry": "2026-12-18", "days": 7, "move_pct": 9.0},
    }
    # Results after the close of an expiry day are answered the session after: the next expiry prices them.
    assert earnings_outlook(filings, None, options, listed("2026-12-18"))["priced"]["expiry"] == "2026-12-24"
    assert earnings_outlook(filings, None, options, listed("2026-12-18", "before_open"))["priced"][
        "expiry"
    ] == ("2026-12-18")
    # A day already past, one whose figures are out, or one the 8-K on file already answers is not "next".
    for stale in (
        listed("2026-12-10"),
        listed("2026-12-11", reported=True),
        {"source": "Finnhub", "dates": []},
        None,
    ):
        assert earnings_outlook(filings, None, options, stale) == estimated
    assert "next_estimate" in earnings_outlook(
        {"earnings_days": ["2026-12-11"]}, None, None, listed("2026-12-11")
    )
    # A company with no results on file yet still has the day its first are listed for.
    assert earnings_outlook(None, None, None, listed("2027-01-05", None)) == {
        "next_scheduled": {"date": "2027-01-05", "session": None, "source": "Finnhub"},
        "days_until": 25,
    }
    assert earnings_outlook(None, None, None, None) is None


async def test_the_calendar_is_read_twice_a_day_and_what_was_kept_outlasts_a_refusal(store, monkeypatch):
    monkeypatch.setattr("advisor.research.market_day", lambda: date(2026, 12, 11))
    asked = []

    class Calendar:
        name, label, fail = "finnhub", "Finnhub", False

        async def earnings_dates(self, symbols, start, end):
            asked.append((symbols, start, end))
            if self.fail:
                raise SourceError(self.name, "HTTP 429", 429)
            return {"MU": [{"date": "2026-12-17", "session": "after_close", "reported": False}]}

    class Market:
        name, label, feeds = "alpaca", "Alpaca", {}

    calendar = Calendar()
    research = Research(store, Market(), None, calendar_sources=[calendar])
    kept = {
        "source": "Finnhub",
        "dates": [{"date": "2026-12-17", "session": "after_close", "reported": False}],
    }
    assert await research.earnings_calendar("MU") == kept
    assert await research.earnings_calendar("MU") == kept
    assert asked == [(["MU"], date(2026, 12, 11), date(2027, 6, 9))]

    clock = [time.time()]
    monkeypatch.setattr("advisor.store.time.time", lambda: clock[0])
    clock[0] += 13 * 3600
    calendar.fail = True
    assert await research.earnings_calendar("MU") == kept and len(asked) == 2
    assert "429" in research.errors["earnings_calendar:finnhub"]
    assert await research.earnings_calendar("MU") == kept and len(asked) == 2  # not asked again at once
    assert await research.earnings_calendar("NVDA") is None and len(asked) == 2

    research.use_calendars([])
    assert await research.earnings_calendar("MU") is None and not research.errors


async def test_every_calendar_is_asked_and_what_they_list_is_put_together(store, monkeypatch):
    monkeypatch.setattr("advisor.research.market_day", lambda: date(2026, 12, 11))

    class Calendar:
        def __init__(self, name, label, listed, connected=True):
            self.name, self.label, self.listed, self.connected = name, label, listed, connected
            self.asked = []

        async def earnings_dates(self, symbols, start, end):
            self.asked += symbols
            if self.listed is None:
                raise SourceError(self.name, "HTTP 502", 502)
            return {symbol: self.listed.get(symbol, []) for symbol in symbols}

    class Market:
        name, label, feeds = "alpaca", "Alpaca", {}

    finnhub = Calendar(
        "finnhub",
        "Finnhub",
        {
            "MU": [{"date": "2026-12-17", "session": None, "reported": False}],
            "NVDA": [{"date": "2027-02-23", "session": "after_close", "reported": False}],
            "AAPL": [{"date": "2027-01-27", "session": None, "reported": False}],
            # Listed, but for the results already on file: as good as nothing to come.
            "OKLO": [{"date": "2026-11-06", "session": None, "reported": False}],
        },
    )

    def held(day, confirmed):
        return [{"date": day, "session": "after_close", "reported": False, "confirmed": confirmed}]

    ant = {"date": "2027-02-23", "session": "before_open", "reported": False, "confirmed": False}
    oklo = {"date": "2027-03-16", "session": "after_close", "reported": False, "confirmed": False}
    robinhood = Calendar(
        "robinhood",
        "Robinhood",
        {
            "MU": held("2026-12-17", True),
            "NVDA": held("2027-02-24", False),
            "AAPL": held("2027-01-28", True),
            "ANT": [ant],
            "OKLO": [oklo],
        },
    )
    research = Research(store, Market(), None, calendar_sources=[finnhub, robinhood])

    async def scheduled(symbol, last=None):
        calendar = await research.earnings_calendar(symbol, last)
        return earnings_outlook(None, None, None, calendar)["next_scheduled"]

    # One day, listed by both: the company's confirmation and the hour come from whichever gives them.
    assert await scheduled("MU", "2026-09-30") == {
        "date": "2026-12-17",
        "session": "after_close",
        "source": "Finnhub",
        "confirmed": True,
        "also": ["Robinhood"],
    }
    # Two days and neither the company's: the first calendar's stands, the other's is shown beside it.
    assert await scheduled("NVDA") == {
        "date": "2027-02-23",
        "session": "after_close",
        "source": "Finnhub",
        "elsewhere": [{"source": "Robinhood", "date": "2027-02-24"}],
    }
    # The day the company itself has set outranks the order the calendars are asked in.
    assert await scheduled("AAPL") == {
        "date": "2027-01-28",
        "session": "after_close",
        "source": "Robinhood",
        "confirmed": True,
        "elsewhere": [{"source": "Finnhub", "date": "2027-01-27"}],
    }
    assert await research.earnings_calendar("ANT") == {"source": "Robinhood", "dates": [ant]}
    assert await research.earnings_calendar("OKLO", "2026-11-06") == {"source": "Robinhood", "dates": [oklo]}
    assert robinhood.asked == finnhub.asked == ["MU", "NVDA", "AAPL", "ANT", "OKLO"]  # each once
    outlook = earnings_outlook(None, None, None, await research.earnings_calendar("ANT"))
    assert outlook["next_scheduled"] == {
        "date": "2027-02-23",
        "session": "before_open",
        "source": "Robinhood",
        "confirmed": False,
    }

    # Neither lists anything: the first answer stands. Robinhood signed out: not asked at all.
    assert await research.earnings_calendar("SPCX") == {"source": "Finnhub", "dates": []}
    robinhood.connected = False
    assert await research.earnings_calendar("GOOG") == {"source": "Finnhub", "dates": []}
    assert "GOOG" not in robinhood.asked

    # Finnhub failing with nothing kept: Robinhood answers, and the failure is still said.
    finnhub.listed, robinhood.connected = None, True
    robinhood.listed["TSLA"] = [{"date": "2027-01-27", "session": "after_close", "reported": False}]
    assert (await research.earnings_calendar("TSLA"))["source"] == "Robinhood"
    assert "502" in research.errors["earnings_calendar:finnhub"]


async def test_finnhub_gives_the_calendar_whoever_gives_prices_and_its_news_only_when_switched_on(tmp_path):
    config = Config(host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="", demo=False)
    store = Store(config.data_dir / "test.sqlite3")
    http = Http("tests")
    try:
        settings = Settings(store)
        assert describe_providers()["finnhub"]["news_switch"] == "finnhub_news"
        settings.update(
            {"sources": {"market": "tiingo", "tiingo_api_key": "fixture", "finnhub_api_key": "fixture"}}
        )
        connections = Connections(http, store, settings, config)
        market, feeds, _ = connections.wired()
        assert market.name == "tiingo" and not feeds
        assert [source.name for source in connections.calendar_sources] == ["finnhub", "robinhood"]
        settings.update({"sources": {"finnhub_news": True}})
        _, feeds, _ = connections.wired()
        assert [feed.name for feed in feeds] == ["finnhub"]
        settings.update({"sources": {"finnhub_api_key": ""}})
        connections.wired()
        assert [source.name for source in connections.calendar_sources] == ["robinhood"]
    finally:
        await http.close()
        store.close()
