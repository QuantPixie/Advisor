"""The track record counts a view once and follows every one of them for the same sessions."""

from datetime import timedelta

from test_service import engine as engine

from advisor.analytics import track
from advisor.util import iso, market_day, parse_iso, utcnow


def advised(engine, symbol: str, stance: str, days_ago: int, mode: str = "simulated") -> None:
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
