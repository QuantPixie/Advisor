"""The latest price is dated by its own time, and never passes for a regular close."""

from datetime import datetime, timedelta

import pytest
from test_service import engine as engine

from advisor import research as research_module
from advisor.analytics.quote_basis import close_conflicts, last_completed_session, phase, quote_basis
from advisor.util import MARKET_TZ, iso

# Monday 28 December 2026; Friday the 25th was a holiday and Thursday the 24th closed at one.
BARS = [
    ["2026-12-22", 99, 99, 99, 99.0, 10],
    ["2026-12-23", 1, 1, 1, 100.0, 10],
    ["2026-12-24", 1, 1, 1, 101.0, 10],
]


def ny(day: int, hour: int, minute: int = 0, month: int = 12, second: int = 1) -> datetime:
    return datetime(2026, month, day, hour, minute, second, tzinfo=MARKET_TZ)


def basis(now: datetime, **more):
    quote = {"price": 123.45, "prev_close": 101.0, "as_of": iso(now), "close": None} | more.pop("quote", {})
    given = {
        "price": quote["price"],
        "price_origin": "quote",
        "quote": quote,
        "quote_read_at": now,
        "quote_source": "alpaca",
        "quote_feed": "sip",
        "bars": BARS,
        "bars_read_on": now.date().isoformat(),
        "bars_source": "alpaca",
        "previous_close": quote["prev_close"],
        "previous_day": None,
        "now": now,
    }
    return quote_basis(**(given | more))


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (ny(28, 3), "overnight"),
        (ny(28, 4), "pre_market"),
        (ny(28, 9, 30), "regular"),
        (ny(28, 15, 59), "regular"),
        (ny(28, 16), "after_hours"),
        (ny(28, 20), "overnight"),
        (ny(24, 12, 59), "regular"),
        (ny(24, 13), "after_hours"),  # the day before Christmas closes at one
        (ny(24, 17), "closed"),
        (ny(24, 21), "closed"),  # no night session before a holiday
        (ny(25, 11), "closed"),
        (ny(27, 19), "closed"),
        (ny(27, 21), "overnight"),  # Sunday evening is Monday's night
        (ny(6, 10, month=7), "regular"),
        (ny(3, 10, month=7), "closed"),  # Independence Day observed
    ],
)
def test_a_price_has_the_phase_of_its_own_time(moment, expected):
    assert phase(moment) == expected


def test_the_last_completed_session_skips_the_holiday_and_knows_the_early_close():
    assert str(last_completed_session(ny(28, 11))) == "2026-12-24"
    assert str(last_completed_session(ny(24, 13, 1))) == "2026-12-24"
    assert str(last_completed_session(ny(24, 12, 59))) == "2026-12-23"


@pytest.mark.parametrize(
    ("stamp", "precision", "day"),
    [
        (None, "missing", None),
        ("soon", "invalid", None),
        ("2026-12-28T10:00:00", "invalid", None),  # no zone, no time
        ("2026-12-29T15:00:00Z", "future", None),
        ("2026-12-28", "date", "2026-12-28"),
        ("2026-12-28T05:00:00Z", "date", "2026-12-28"),  # Alpaca's daily bar, standing in for a trade
        ("2026-12-28T00:00:00Z", "ambiguous", None),
    ],
)
def test_a_price_without_its_time_is_unknown_and_never_now(stamp, precision, day):
    latest = basis(ny(28, 18), quote={"as_of": stamp})["latest_price"]
    assert latest["observed_at"] is None and latest["phase"] == "unknown"
    assert (latest["time_precision"], latest["new_york_date"]) == (precision, day)


def test_a_night_price_belongs_to_the_coming_session():
    latest = basis(ny(27, 21))["latest_price"]
    assert (latest["new_york_date"], latest["session_date"]) == ("2026-12-27", "2026-12-28")


def test_a_close_is_confirmed_only_by_the_consolidated_quote_after_the_auction_settled():
    quote = {"close": 120.0}
    found = basis(ny(28, 18), quote=quote)
    assert found["last_confirmed_close"]["price"] == 120.0
    assert found["last_confirmed_close"]["date"] == "2026-12-28"
    assert found["last_confirmed_close"]["is_latest_completed_session"] is True
    assert found["latest_price"]["equals_confirmed_close"] is False
    # Too soon after the bell, read before it, or from one venue: Thursday's stays the last one known.
    for more in (
        {"quote_read_at": ny(28, 16, 3)},
        {"quote_read_at": None},
        {"quote_feed": "delayed_sip"},
    ):
        known = basis(ny(28, 18), quote=quote, **more)["last_confirmed_close"]
        assert (known["date"], known["is_latest_completed_session"]) == ("2026-12-24", False)
    assert basis(ny(28, 18), quote=quote, quote_feed="iex")["last_confirmed_close"] is None


def test_daily_history_alone_confirms_nothing():
    assert basis(ny(28, 11), quote={"prev_close": 101.6})["last_confirmed_close"] is None  # adjusted since
    found = basis(ny(28, 11))
    assert found["last_confirmed_close"]["evidence"] == "quote_previous_close_and_daily_bar"
    assert found["previous_close"] == {"price": 101.0, "date": "2026-12-24", "confirmed": True}
    # Fetched on the 24th, that day's bar may have been unfinished.
    assert basis(ny(28, 11), bars_read_on="2026-12-24")["last_confirmed_close"] is None


def test_a_daily_bar_that_stands_in_for_a_quote_has_a_date_and_no_time():
    latest = basis(ny(28, 11), price=101.0, price_origin="daily_bar", quote={})["latest_price"]
    assert latest["observed_at"] is None and latest["new_york_date"] == "2026-12-24"
    assert latest["equals_confirmed_close"] is True


AFTER = basis(ny(28, 18), quote={"close": 120.0})


@pytest.mark.parametrize(
    "text",
    [
        "今日收盘价为 123.45 美元，量能放大。",
        "股价当天下跌3.1%，收在123.45美元。",
        "123.45美元的收盘价已下跌1%，反映了听证和迟报担忧。",
        "公司今天收于$123.45。",
        "12月28日收盘价 123.45 美元。",
        "2026-12-28 收盘价：123.45。",
        "现价 123.45 美元（今日收盘价）。",
        "The stock closed today at $123.45.",
        "It closed at $123.45 on Dec. 28.",
        "Today's official close was $123.45.",
    ],
)
def test_the_latest_price_called_the_known_close_is_a_conflict(text):
    (found,) = close_conflicts(text, AFTER)
    assert found["reason"] == "differs_from_confirmed_close"
    assert (found["price"], found["confirmed_close"], found["phase"]) == (123.45, 120.0, "after_hours")


@pytest.mark.parametrize(
    "text",
    [
        "今日收盘价 120.00 美元，盘后报 123.45 美元。",
        "盘后 123.45，今日收盘价 120。",
        "今日收盘后报 123.45 美元。",
        "若今日收盘价为 123.45 美元，则减仓。",
        "今日收盘价 123.45 以上才加仓。",
        "计划：今日收盘价 123.45 时复核。",
        "报道称“今日收盘价 123.45 美元”。",
        "123.45 美元不是今日收盘价。",
        "12月10日发布财报，当日收盘价 123.45 美元。",
        "昨日收盘价 123.45 美元。",
        "如果股价当天跌3%，收在123.45美元，才重新看。",
        "假如当天收跌3%，报123.45美元，就重新评估。",
        "上个月123.45美元的收盘价已被突破。",
        "今日收盘价 1123.45 美元。",
        "今日收盘价 123.456 美元。",
        "最新价 123.45 美元。",
        "If it closed today at $123.45, trim.",
        "Buy on a close above $123.45 today.",
        'The note said "closed today at $123.45".',
        "It traded at $123.45 after today's close.",
        "It closed at $123.45 on Dec. 10.",
        "",
    ],
)
def test_plans_quotations_and_other_figures_are_left_alone(text):
    assert close_conflicts(text, AFTER) == []


def test_without_proof_there_is_no_conflict():
    text = "今日收盘价 123.45 美元。"
    assert close_conflicts(text, None) == []
    assert close_conflicts(text, basis(ny(28, 18))) == []  # today's close is not confirmed
    assert close_conflicts(text, basis(ny(28, 18), quote={"close": 123.45})) == []  # it is the close


def test_a_session_still_on_has_no_close_unless_the_text_came_after_the_bell():
    unconfirmed = basis(ny(28, 15, 55), quote={"prev_close": None})
    text = "今日收盘价 123.45 美元。"
    assert close_conflicts(text, unconfirmed)[0]["reason"] == "session_not_closed"
    assert close_conflicts(text, unconfirmed, written_at=ny(28, 15, 57))
    assert close_conflicts(text, unconfirmed, written_at=ny(28, 16, 4)) == []


async def test_the_snapshot_says_what_its_own_price_rests_on(engine, monkeypatch):
    """Through the real refresh, push and fold: after the bell ``market.price`` is the late trade."""
    research, now = engine.research, ny(28, 18)
    monkeypatch.setattr(research_module, "utcnow", lambda: now)
    monkeypatch.setattr(
        research_module, "market_day", lambda moment=None: (moment or now).astimezone(MARKET_TZ).date()
    )

    async def quotes(symbols):
        row = {"price": 121.0, "prev_close": 101.0, "change_pct": 19.8, "day_volume": 50.0, "close": 120.0}
        return {s: row | {"as_of": iso(now - timedelta(minutes=9)), "quote_feed": "sip"} for s in symbols}

    async def daily_bars(symbols, start):
        return {s: [*BARS, ["2026-12-28", 119, 121, 118, 120.0, 40]] for s in symbols}

    monkeypatch.setattr(research.market, "quotes", quotes)
    monkeypatch.setattr(research.market, "daily_bars", daily_bars)
    await research.refresh_quotes(["NVDA"])
    research.tick({"NVDA": (123.45, iso(now))})
    engine.store.add_watch("NVDA", "NVIDIA", None)
    picture = await research.snapshot(engine.store.watch("NVDA"), options=False)
    found = picture["quote_basis"]
    assert picture["market"]["price"] == found["latest_price"]["price"] == 123.45
    assert found["latest_price"]["observed_at"] == iso(now)
    assert found["latest_price"]["phase"] == "after_hours"
    assert found["last_confirmed_close"]["price"] == 120.0
    assert found["previous_close"]["date"] == "2026-12-24"
    assert "quote_basis" not in picture["market"]


async def test_a_refresh_while_the_benchmark_is_read_does_not_date_the_older_quote(engine, monkeypatch):
    research, clock = engine.research, [ny(28, 16, 1)]
    monkeypatch.setattr(research_module, "utcnow", lambda: clock[0])
    monkeypatch.setattr(
        research_module, "market_day", lambda moment=None: (moment or clock[0]).astimezone(MARKET_TZ).date()
    )
    close = [119.0]  # not settled yet

    async def quotes(symbols):
        row = {"price": 121.0, "prev_close": 101.0, "change_pct": 19.8, "day_volume": 50.0, "close": close[0]}
        return {s: row | {"as_of": iso(clock[0]), "quote_feed": "sip"} for s in symbols}

    async def daily_bars(symbols, start):
        return {s: BARS for s in symbols}

    monkeypatch.setattr(research.market, "quotes", quotes)
    monkeypatch.setattr(research.market, "daily_bars", daily_bars)
    await research.refresh_quotes(["NVDA"])
    bars = research.bars

    async def interrupted(symbol):
        if symbol == research_module.BENCHMARK:
            clock[0], close[0] = ny(28, 16, 6), 120.0
            await research.refresh_quotes(["NVDA"])
        return await bars(symbol)

    monkeypatch.setattr(research, "bars", interrupted)
    _, found = await research._market_reading("NVDA")
    assert found["last_confirmed_close"]["date"] == "2026-12-24"  # never 119.0 as the 28th's
    _, found = await research._market_reading("NVDA")
    assert found["last_confirmed_close"]["price"] == 120.0
    research.use(research.market)
    assert research._quotes_asked_at == {}


async def test_the_overview_reads_the_history_no_more_often_than_before(engine, monkeypatch):
    research = engine.research
    await research.warm(["NVDA"])
    read, seen = research._daily, []
    monkeypatch.setattr(research, "_daily", lambda symbol: seen.append(symbol) or read(symbol))
    await research.bars("NVDA")
    alone = len(seen)
    seen.clear()
    assert await research.market_view("NVDA", overview=True)
    assert len(seen) == alone


def test_the_utc_date_is_never_read_as_tomorrows_new_york_after_hours_story():
    from advisor.analytics.quote_basis import displaced_news, eastern

    assert eastern("2030-04-16") is None
    assert eastern("2030-04-16T00:30:00") is None
    stamp = eastern("2026-12-29T00:15:00Z")
    assert stamp == "2026-12-28T19:15:00-05:00"
    refs = [{"ref": "n7", "published_et": stamp}]
    assert displaced_news("12月29日盘后两家媒体转述了公告[n7]。", refs, ny(28, 19, 45))
    assert displaced_news("12月29日盘后快讯转述了取消项目计划的报道[n7]。", refs, ny(28, 19, 45))
    for text in (
        "12月28日盘后媒体转述了公告[n7]。",
        "12月29日盘后公司将发布公告[n7]。",
        "12月29日盘后两家媒体转述了公告[n8]。",
        "若12月29日盘后发布了公告[n7]。",
    ):
        assert not displaced_news(text, refs, ny(28, 19, 45))


def test_an_overnight_quote_cannot_replace_the_preceding_known_close():
    late = basis(ny(29, 1), bars=[*BARS, ["2026-12-28", 1, 1, 1, 120, 10]], quote={"prev_close": 120})
    assert close_conflicts("公司当天收涨3%，报123.45美元。", late)
    assert not close_conflicts("公司当天收涨3%，报120美元。隔夜现报123.45美元。", late)
