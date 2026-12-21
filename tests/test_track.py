"""The track record counts a view once and follows every one of them for the same sessions."""

from datetime import datetime, timedelta

from test_service import engine as engine

from advisor.analytics import track
from advisor.util import MARKET_TZ, iso, market_day, parse_iso, utcnow


def advised(engine, symbol: str, stance: str, days_ago: int, mode: str = "simulated", **fields) -> None:
    engine.store.add_advisory(
        {
            "symbol": symbol,
            "created_at": iso(utcnow() - timedelta(days=days_ago)),
            "trigger": "news",
            "news_ids": [],
            "headline": "test",
            "stance": stance,
            "conviction": 50,
            "importance": 30,
            "price": 100.0,
            "benchmark_price": 400.0,
            "analysis": {},
            "context": {"data_mode": mode},
            **fields,
        }
    )


async def test_the_scorecard_follows_each_view_for_the_same_sessions(engine):
    engine.store.add_watch("NVDA", "NVIDIA", None)
    for stance, days_ago in (("buy", 200), ("hold", 120), ("hold", 119), ("watch", 100), ("buy", 50)):
        advised(engine, "NVDA", stance, days_ago)
    advised(engine, "NVDA", "accumulate", 49)  # still leaning up: the view of the day before
    advised(engine, "NVDA", "reduce", 2)
    advised(engine, "NVDA", "avoid", 40, mode="live")  # given on other prices: never scored on these
    await engine.research.refresh_quotes(["NVDA"])

    card = await engine.scorecard()
    assert card["sessions"] == list(track.HORIZONS)
    up, flat, down = card["views"]
    # The oldest is past the half year the card looks back over. Of the rest: three pieces of advice
    # that leaned neither way were one view, two that leaned up another, and the last is a third.
    assert (flat["count"], flat["advisories"]) == (1, 3)
    assert (up["count"], up["advisories"]) == (1, 2)
    assert (down["count"], down["advisories"]) == (1, 1)
    quarter, month, week = (flat["horizons"][sessions] for sessions in (60, 20, 5))
    assert quarter["count"] == month["count"] == week["count"] == 1 and week["pending"] == 0
    assert week["right"] is None  # a view that leaned neither way is not called right or wrong
    assert (
        up["horizons"][20]["count"] == 1 and up["horizons"][60]["pending"] == 1
    )  # fifty days: no quarter yet
    assert up["horizons"][20]["leaned"] == 1 and up["horizons"][20]["right"] in (0, 1)
    assert down["horizons"][5] == {
        "count": 0,
        "pending": 1,
        "matched": 0,
        "missing_price": 0,
        "missing_benchmark": 0,
        "unknown_calendar": 0,
        "ties": 0,
        "symbols": 0,
        "overlap": 0,
        "interior_gaps": 0,
        "average_return_pct": None,
        "average_excess_pct": None,
        "right": None,
        "leaned": 0,
    }
    # Each piece of advice still shows where it stands today, and now its own spans beside that.
    row = next(row for row in card["rows"] if row["stance"] == "accumulate")
    # Counted from the session after the day it was given, that day as New York has it (after 19:00 it
    # is still the day before there, though the stamp is in UTC).
    given = market_day(parse_iso(row["created_at"])).isoformat()
    assert row["horizons"][20]["from"] > given or row["horizons"][20]["from"] == given
    assert row["horizons"][20]["to"] < market_day().isoformat()  # never a session that is still open


def test_short_session_missing_endpoints_and_overlapping_runs():
    closes = [datetime(2026, 11, 27, 13, tzinfo=MARKET_TZ)] + [
        datetime(2026, 11, 30, 16, tzinfo=MARKET_TZ) + timedelta(days=i) for i in range(5)
    ]
    closes.append(datetime(2026, 12, 7, 16, tzinfo=MARKET_TZ))
    bars = [[market_day(t).isoformat(), 0, 0, 0, 100] for t in closes]
    market = [bar[:] for bar in bars]
    bars[3][4] = 100.04
    start = closes[0]
    week = track.aged(bars[:2] + bars[3:], market, start, (2,), closes=closes, raw=True)[2]
    assert week["from"] == "2026-11-30" and week["to"] == "2026-12-02" and week["interior_gap"]
    assert track.correct(1, week["excess_pct"]) and not track.correct(-1, week["excess_pct"])
    assert track.correct(-1, -week["excess_pct"]) and track.correct(-1, 0) is None

    def view(stock, benchmark, written):
        return {
            "symbol": "EXM",
            "direction": 1,
            "horizons": track.aged(stock, benchmark, written, (2,), closes=closes),
        }

    result = track.tally(
        [
            view(bars, market, start),
            view(bars, market, closes[1]),
            view([], market, start),
            view(bars, [], closes[3]),
            view([], [], closes[4]),
        ],
        2,
    )
    assert (result["symbols"], result["overlap"], result["ties"], result["leaned"], result["right"]) == (
        1,
        1,
        1,
        1,
        1,
    )
    assert (result["missing_price"], result["missing_benchmark"], result["pending"]) == (1, 1, 1)


async def test_quote_and_settled_samples_are_separate_and_weekends_do_not_age_calls(engine, monkeypatch):
    from advisor.research import BENCHMARK

    friday = datetime(2026, 3, 6, 12, tzinfo=MARKET_TZ)

    def clock(days):
        monkeypatch.setattr("advisor.engine.utcnow", lambda: friday + timedelta(days=days))

    for symbol, stance, extra in [
        ("EXM", "buy", {}),
        ("EXN", "buy", {"benchmark_price": None}),
        ("EXO", "hold", {"price": None}),
        ("EXP", "hold", {}),
        (BENCHMARK, "reduce", {}),
    ]:
        advised(engine, symbol, stance, 0, created_at=iso(friday), **extra)

    async def bars(names):
        return {
            name: [
                [(friday + timedelta(days=i)).date().isoformat(), 0, 0, 0, 100 + i]
                for i in (0, 3, 4, 5, 6, 7)
            ]
            for name in names
        }

    monkeypatch.setattr(engine.research, "reference_bars", bars)
    monkeypatch.setattr(
        engine.research,
        "quote",
        lambda symbol: {"price": 400 if symbol == BENCHMARK else 100.04 if symbol == "EXM" else 102},
    )
    clock(1)
    assert not (await engine.scorecard())["rows"]
    clock(8)
    card = await engine.scorecard()
    up, flat, down = card["groups"]
    assert (up["count"], up["matched"], up["leaned"], up["right"]) == (2, 1, 1, 1)
    assert flat["missing_price"] == 1 and flat["average_excess_pct"] == 2 and flat["hit_rate_pct"] is None
    assert down["ties"] == 1 and down["hit_rate_pct"] is None
    assert card["coverage"][5]["count"] == 5
    assert card["coverage"][20]["pending"] == 5
