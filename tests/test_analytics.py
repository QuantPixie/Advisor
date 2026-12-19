from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta

import numpy as np
import pytest

from advisor.analytics import fundamentals as F
from advisor.analytics import peers as peers_rules
from advisor.analytics import track
from advisor.analytics.market import (
    annual_volatility,
    drawdown_episodes,
    earnings_reactions,
    large_moves,
    market_metrics,
    reaction_day,
    regular_session,
    run_up_before,
    weekly_bars,
    with_live_quote,
)
from advisor.analytics.newsflow import explained
from advisor.analytics.options import grid, options_metrics
from advisor.sources.demo import DemoMarket
from advisor.util import MARKET_TZ, iso, market_day, parse_iso


def test_market_metrics_cover_trend_volatility_and_relative_strength(demo_bars):
    metrics = market_metrics(demo_bars["NVDA"], benchmark_bars=demo_bars["SPY"])
    assert metrics["price"] == demo_bars["NVDA"][-1][4]
    assert metrics["trend"]["label"] in {"上升趋势", "震荡", "下降趋势"}
    assert 0 <= metrics["volatility"]["gauge"] <= 100
    assert metrics["range_52w"]["low"] <= metrics["price"] <= metrics["range_52w"]["high"]
    assert 0.2 < metrics["relative"]["beta_1y"] < 3
    assert metrics["drawdown"]["max_1y_pct"] <= 0
    assert (
        metrics["history_sessions"] == len(demo_bars["NVDA"])
        and metrics["volatility"]["hv_recent_pct"] is None
    )


def test_a_stock_that_has_only_just_listed_gets_the_numbers_its_few_sessions_support(demo_bars):
    """Six sessions after an IPO there is a price, a range and a rough idea of how wild it is."""
    week = market_metrics(demo_bars["NVDA"][-6:], benchmark_bars=demo_bars["SPY"])
    assert week["history_sessions"] == 6 and week["trend"]["label"] == "上市不久"
    assert week["price"] == demo_bars["NVDA"][-1][4] and week["returns_pct"]["5d"] is not None
    assert week["returns_pct"]["1m"] is None and week["trend"]["ma20"] is None  # windows that do not fit yet
    volatility = week["volatility"]
    assert volatility["hv20_pct"] is None and volatility["hv_recent_pct"] > 0  # estimated from what there is
    assert volatility["gauge"] is not None and volatility["daily_sigma_pct"] > 0 and volatility["atr_pct"] > 0
    assert week["range_52w"]["low"] <= week["price"] <= week["range_52w"]["high"]  # the range since listing
    assert week["relative"]["beta_1y"] is None and week["liquidity"]["dollar_volume_20d"] > 0
    assert annual_volatility(week) == volatility["hv_recent_pct"]

    two_days = market_metrics(demo_bars["NVDA"][-2:])
    assert two_days["change_pct"] is not None and two_days["volatility"]["gauge"] is None
    assert market_metrics(demo_bars["NVDA"][-1:]) is None  # one bar is a price, not a history


def test_drawdown_episode_records_depth_and_time_under_water():
    days = [f"2026-01-{day:02d}" for day in range(1, 8)]
    closes = np.array([100, 110, 80, 70, 90, 111, 112], dtype=float)
    episodes = drawdown_episodes(days, closes)
    assert episodes == [
        {"peak_day": "2026-01-02", "trough_day": "2026-01-04", "depth_pct": -36.4, "underwater_days": 4}
    ]
    assert drawdown_episodes(days[:4], closes[:4])[0]["underwater_days"] is None  # not yet recovered


def test_live_quote_never_invents_a_weekend_session():
    bars = [["2026-11-25", 10, 11, 9, 10, 100], ["2026-11-27", 10, 12, 10, 11, 200]]
    friday_trade = {"price": 11.5, "day_volume": 250, "as_of": "2026-11-27T20:59:00Z"}
    assert with_live_quote(bars, friday_trade)[-1] == ["2026-11-27", 10, 12, 10, 11.5, 250]
    premarket_monday = {"price": 12.5, "day_volume": 0, "as_of": "2026-11-30T12:00:00Z"}
    assert with_live_quote(bars, premarket_monday)[-1][:2] == ["2026-11-30", 12.5]
    stale = {"price": 9.0, "as_of": "2026-11-20T20:00:00Z"}
    assert with_live_quote(bars, stale) == bars
    no_volume = {"price": 12.5, "day_volume": None, "as_of": "2026-11-30T15:00:00Z"}
    assert with_live_quote(bars, no_volume) == bars  # a feed whose quotes carry no volume opens no day
    assert with_live_quote(bars, {**no_volume, "as_of": "2026-11-27T20:59:00Z"})[-1] == [
        "2026-11-27",
        10,
        12.5,
        10,
        12.5,
        200,
    ]


def test_weekly_bars_and_the_regular_session_filter():
    week = [
        ["2026-11-23", 10.0, 12.0, 9.0, 11.0, 100],
        ["2026-11-24", 11.0, 15.0, 10.5, 14.0, 200],
        ["2026-11-27", 14.0, 14.5, 8.0, 9.0, 300],
        ["2026-11-30", 9.0, 9.5, 8.5, 9.2, 50],
    ]
    assert weekly_bars(week) == [
        ["2026-11-23", 10.0, 15.0, 8.0, 9.0, 600],
        ["2026-11-30", 9.0, 9.5, 8.5, 9.2, 50],
    ]

    def bar(clock: str) -> list:
        return [int(datetime.fromisoformat(f"2026-11-27T{clock}:00-05:00").timestamp()), 1, 1, 1, 1, 1]

    five_minute = [bar("09:25"), bar("09:30"), bar("15:55"), bar("16:00")]
    assert regular_session(five_minute, 5) == five_minute[1:3]
    hourly = [bar("08:00"), bar("09:00"), bar("15:00"), bar("16:00")]
    assert regular_session(hourly, 60) == hourly[1:3]  # the 09:00 bar contains the open


def test_run_up_flags_a_move_that_preceded_the_news(demo_bars):
    bars = [list(bar) for bar in demo_bars["NVDA"][-120:]]
    # Three times a random day's volume can be less than the trailing mean.
    baseline = float(np.mean([bar[5] for bar in bars[-24:-4]]))
    for offset, bar in enumerate(bars[-4:-1]):  # three sessions of +6% on triple volume
        bar[4] = bars[-5][4] * 1.06 ** (offset + 1)
        bar[5] = round(baseline * 3)
    signal = run_up_before(bars, bars[-1][0])
    assert signal["return_pct"] > 15 and signal["sigmas"] > 2 and signal["volume_ratio"] == 3.0


def test_options_metrics_read_the_chain(demo_bars):
    spot = demo_bars["NVDA"][-1][4]
    chain = asyncio.run(DemoMarket().option_chain("NVDA", spot))
    metrics = options_metrics(
        chain, spot, market_day(), realised_vol_pct=30.0, iv_history=[30.0] * 25 + [60.0]
    )
    move = metrics["expected_move"]
    assert move["low"] < spot < move["high"] and move["days"] >= 5
    assert metrics["put_wall"] <= spot <= metrics["call_wall"]
    assert metrics["ladder_basis"] == "open_interest" and len(metrics["ladder"]) == 21
    assert 0 <= metrics["iv_rank"] <= 100
    assert options_metrics([], spot, market_day()) is None

    shown = grid(chain, spot, market_day())
    rows = [dict(zip(shown["columns"], row, strict=True)) for row in shown["expiries"][0]["rows"]]
    furthest = max(contract["expiry"] for contract in chain)
    assert 3 <= len(shown["expiries"]) <= 4 and shown["expiries"][-1]["expiry"] == furthest
    assert all(entry["days"] >= 5 for entry in shown["expiries"]) and len(rows) == 9
    assert rows[0]["strike"] < spot * 0.85 and rows[-1]["strike"] > spot * 1.15
    assert all(row["put_bid"] <= row["put_ask"] for row in rows)
    assert all(row["call_delta"] >= 0 >= row["put_delta"] for row in rows)
    assert grid([], spot, market_day()) is None


def _fact(start, end, value, filed="2026-01-01"):
    return {"start": start, "end": end, "val": value, "filed": filed}


COMPANY_FACTS = {
    "facts": {
        "us-gaap": {
            "Revenues": {
                "units": {
                    "USD": [
                        _fact("2025-01-01", "2025-03-31", 100),
                        _fact("2025-01-01", "2025-06-30", 220),
                        _fact("2025-01-01", "2025-09-30", 360),
                        _fact("2025-01-01", "2025-12-31", 520),
                        _fact("2024-01-01", "2024-12-31", 400),
                        _fact("2024-10-01", "2024-12-31", 110),
                    ]
                }
            },
            "NetIncomeLoss": {"units": {"USD": [_fact("2025-01-01", "2025-12-31", 52)]}},
            "NetCashProvidedByUsedInOperatingActivities": {
                "units": {"USD": [_fact("2025-01-01", "2025-12-31", 80)]}
            },
            "PaymentsToAcquirePropertyPlantAndEquipment": {
                "units": {"USD": [_fact("2025-01-01", "2025-12-31", 20)]}
            },
            "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [{"end": "2025-12-31", "val": 300}]}},
            "LongTermDebtNoncurrent": {"units": {"USD": [{"end": "2025-12-31", "val": 100}]}},
            "StockholdersEquity": {"units": {"USD": [{"end": "2025-12-31", "val": 500}]}},
            "WeightedAverageNumberOfDilutedSharesOutstanding": {
                "units": {
                    "shares": [_fact("2024-01-01", "2024-12-31", 10), _fact("2025-01-01", "2025-12-31", 11)]
                }
            },
        }
    }
}


def test_fundamentals_derive_quarters_from_year_to_date_totals():
    facts = F.extract(COMPANY_FACTS)
    assert [quarter["value"] for quarter in facts["revenue_quarters"]][-4:] == [100, 120, 140, 160]
    assert facts["revenue_ttm"] == 520
    assert facts["revenue_yoy_pct"] == 45.5  # 160 against 110 a year earlier
    assert facts["free_cash_flow_ttm"] == 60 and facts["net_cash"] == 200
    assert facts["shares"] == 11 and facts["share_change_yoy_pct"] == 10.0  # averages are never differenced
    assert F.extract({"facts": {"ifrs-full": {}}})["available"] is False


def test_holdability_separates_fortress_from_cash_burner():
    market = {"price": 50.0, "volatility": {"hv60_pct": 25.0}, "drawdown": {"max_1y_pct": -15.0}}
    strong = F.extract(COMPANY_FACTS) | {"share_change_yoy_pct": 0.5}
    fortress = F.holdability(strong, {"market_cap": 5e10}, market)
    assert fortress["grade"] == "A" and not fortress["warnings"]

    burner = {
        "available": True,
        "net_income_ttm": -50,
        "free_cash_flow_ttm": -60,
        "operating_margin_pct": -40,
        "net_cash": 30,
        "runway_months": 6,
        "share_change_yoy_pct": 45.0,
    }
    wild = {"price": 2.0, "volatility": {"hv60_pct": 120.0}, "drawdown": {"max_1y_pct": -80.0}}
    fragile = F.holdability(burner, {"market_cap": 9e7}, wild)
    assert fragile["grade"] == "E" and len(fragile["warnings"]) >= 4

    unknown = F.holdability({"available": False}, {"market_cap": None}, None)
    assert (
        unknown["grade"] in "CD" and unknown["data_complete"] is False
    )  # ignorance is neither safe nor dangerous

    # A fund nothing was read of is no longer rated on its swings alone: a calm year cannot earn it a
    # good grade, and a violent one still counts against it (what a fund is rated on: test_funds.py).
    quiet = F.holdability(
        {"available": False, "fund": True},
        {"market_cap": None},
        {"volatility": {"hv60_pct": 14.0}, "drawdown": {"max_1y_pct": -12.0}},
    )
    violent = F.holdability(
        {"available": False, "fund": True},
        {"market_cap": None},
        {"volatility": {"hv60_pct": 85.0}, "drawdown": {"max_1y_pct": -70.0}},
    )
    assert quiet["grade"] == "C" and quiet["data_complete"] is False and violent["grade"] == "D"


def test_position_cap_shrinks_with_volatility_and_manipulation_risk():
    assert F.position_cap_pct("A", 25.0, 10) == 10.0
    assert F.position_cap_pct("A", 80.0, 60) == 3.0
    assert F.position_cap_pct("E", 90.0, 80) == 0.5


# --- which way the business is going ---------------------------------------------------------------

QUARTER_SPANS = [
    (f"{year}-{start}", f"{year}-{end}")
    for year in (2024, 2025, 2026)
    for start, end in (("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30"), ("10-01", "12-31"))
][:11]  # eleven quarters, the last ending 2026-09-30
QUARTER_ENDS = [end for _, end in QUARTER_SPANS]
SEEN_ON = date(2026, 11, 20)


def _company(revenue, cost, *, inventory=None, receivables=None, extra=None, million=1e6):
    """Company facts with one figure a quarter for each series given, in millions."""

    def flows(values, spans=QUARTER_SPANS):
        return {
            "units": {
                "USD": [
                    _fact(start, end, value * million)
                    for (start, end), value in zip(spans, values, strict=False)
                ]
            }
        }

    def balances(values):
        return {
            "units": {
                "USD": [
                    {"end": end, "val": value * million}
                    for end, value in zip(QUARTER_ENDS, values, strict=False)
                ]
            }
        }

    facts = {"Revenues": flows(revenue), "CostOfRevenue": flows(cost)}
    if inventory:
        facts["InventoryNet"] = balances(inventory)
    if receivables:
        facts["AccountsReceivableNetCurrent"] = balances(receivables)
    return {"facts": {"us-gaap": facts | {name: balances(values) for name, values in (extra or {}).items()}}}


def _trends(*args, **kwargs):
    return F.extract(_company(*args, **kwargs), today=SEEN_ON)["trends"]


def _named(trends):
    return {entry["key"]: entry for entry in trends["notable"]}


STEADY = [1000] * 11
HALF = [500] * 11


def test_trends_read_each_quarter_against_the_same_quarter_a_year_earlier():
    revenue = [1000, 1000, 1000, 1000, 1100, 1100, 1100, 1100, 1210, 1210, 1210]
    cost = [600, 600, 600, 600, 660, 660, 660, 660, 787, 787, 787]
    trends = _trends(revenue, cost, inventory=[600] * 11, receivables=[400] * 11)
    assert trends["available"] and trends["filed"] == "2026-01-01"
    assert [row["end"] for row in trends["quarters"]] == QUARTER_ENDS[-6:]  # six quarters, oldest first
    latest = trends["quarters"][-1]
    assert latest["revenue_yoy_pct"] == 10.0
    assert latest["gross_margin_pct"] == 35.0 and latest["gross_margin_yoy_pp"] == -5.0
    # Ninety-two days of the quarter's cost: the average of the balance it opened and closed with.
    assert latest["inventory_days"] == round(600 / 787 * 92) == 70
    assert latest["receivable_days"] == round(400 / 1210 * 92)
    assert latest["inventory_days_yoy_pct"] == round((600 / 787) / (600 / 660) * 100 - 100, 1)


def test_a_change_is_named_only_once_it_has_lasted_two_quarters():
    # Inventory a fifth above a year earlier against the same cost of sales: in the latest quarter only.
    once = _trends(STEADY, HALF, inventory=[*[500] * 9, 500, 700])
    assert not once["notable"]
    twice = _trends(STEADY, HALF, inventory=[*[500] * 8, 500, 700, 700])
    slower = _named(twice)["inventory_slower"]
    assert slower["since"] == "2026-06-30" and slower["quarters"] == 2
    assert slower["label"] == "库存周转变慢" and "去年同季" in slower["detail"]
    # A quarter between that does not hold breaks the run: what is named is what has gone on without a gap.
    broken = _trends(STEADY, HALF, inventory=[*[500] * 6, 700, 700, 500, 500, 700])
    assert not broken["notable"]


def test_stock_that_starts_to_build_while_sales_soar_is_named_before_it_passes_last_years_level():
    # Sales up several times over and cost with them, so the days of inventory are still fewer than a
    # year ago; but they have risen two quarters running, and by more than the season did last year.
    revenue = [200, 220, 240, 260, 300, 400, 600, 800, 1000, 1300, 1500]
    cost = [150, 160, 170, 180, 190, 220, 280, 330, 380, 430, 470]
    inventory = [300, 310, 320, 330, 330, 330, 340, 350, 420, 560, 700]
    trends = _trends(revenue, cost, inventory=inventory)
    rising = _named(trends)["inventory_rising"]
    assert rising["since"] == "2026-06-30" and rising["quarters"] == 2
    assert trends["quarters"][-2]["inventory_days_yoy_pct"] < 0 < trends["quarters"][-1]["revenue_yoy_pct"]
    assert "inventory_slower" not in _named(trends)  # one name for one thing
    # The same build every third quarter of every year is the season, and is no news.
    seasonal = _trends(STEADY, HALF, inventory=[500, 500, 600, 700, 500, 500, 600, 700, 500, 500, 600])
    assert not seasonal["notable"]


def test_growth_that_slows_and_a_margin_that_narrows_are_named_with_their_figures():
    revenue = [100, 100, 100, 100, 140, 140, 140, 140, 196, 182, 168]  # +40%, +30%, +20% on the year
    slowing = _named(_trends(revenue, [value * 0.5 for value in revenue]))["growth_slowing"]
    assert slowing["quarters"] == 2 and "40.0%、30.0%、20.0%" in slowing["detail"]
    # A margin two points under last year's twice running. Once is not yet a change, however far
    # it fell: it is in the table for whoever reads it, and is named if the next quarter bears it out.
    narrow = _named(_trends(STEADY, [*[500] * 9, 520, 520]))["margin_narrower"]
    assert narrow["quarters"] == 2 and narrow["since"] == "2026-06-30"
    assert not _trends(STEADY, [*[500] * 10, 520])["notable"]
    fell = _trends(STEADY, [*[500] * 10, 600])
    assert not fell["notable"] and fell["quarters"][-1]["gross_margin_yoy_pp"] == -10.0
    later = _named(_trends(STEADY, HALF, receivables=[*[400] * 8, 480, 560, 560]))["collection_slower"]
    assert later["quarters"] == 2 and "应收账款周转" in later["detail"]


def test_what_cannot_be_compared_is_not_named_and_the_reason_is_given():
    build = [*[500] * 8, 500, 700, 700]
    # A business too small for a percentage to mean anything.
    small = _trends([20] * 11, [10] * 11, inventory=[value / 50 for value in build])
    assert not small["notable"] and any("营收基数还小" in reason for reason in small["skipped"])
    # One that hardly stocks anything: its days of inventory are not worked out at all.
    thin = _trends(STEADY, HALF, inventory=[value / 20 for value in build])
    assert thin["quarters"][-1]["inventory_days"] is None and any(
        "5%" in reason for reason in thin["skipped"]
    )
    # One that bought another business within the year: goodwill up by a tenth of what it owned.
    bought = _trends(
        STEADY,
        HALF,
        inventory=build,
        extra={"Assets": [5000] * 11, "Goodwill": [*[100] * 9, 700, 700]},
    )
    assert not bought["notable"] and any("商誉" in reason for reason in bought["skipped"])
    # Assets alone prove nothing: a company whose profits pile up has bought nobody.
    grown = _trends(STEADY, HALF, inventory=build, extra={"Assets": [*[5000] * 9, 7000, 9000]})
    assert "inventory_slower" in _named(grown)
    # Figures half a year old and more are history, not a change to look into.
    assert not F.extract(_company(STEADY, HALF, inventory=build), today=date(2027, 6, 1))["trends"]["notable"]
    # A balance dated ten days off the quarter's end is not that quarter's.
    off = _company(STEADY, HALF, inventory=build)
    off["facts"]["us-gaap"]["InventoryNet"]["units"]["USD"][-1]["end"] = "2026-10-10"
    assert F.extract(off, today=SEEN_ON)["trends"]["quarters"][-1]["inventory_days"] is None
    # Under five quarters there is no year to compare with.
    short = F.extract(_company(STEADY[:4], HALF[:4]), today=SEEN_ON)["trends"]
    assert short["available"] is False and short["reason"]


def test_a_fourth_quarter_nobody_reported_alone_is_its_year_less_the_three_before_it():
    def reported(quarters, year_total):
        singles = [
            _fact(start, end, value)
            for (start, end), value in zip(QUARTER_SPANS[4:7], quarters, strict=False)
        ]
        return {"units": {"USD": [*singles, _fact("2025-01-01", "2025-12-31", year_total)]}}

    facts = {"facts": {"us-gaap": {"Revenues": reported([100, 110, 120], 460)}}}
    assert F._quarterly(facts["facts"]["us-gaap"]["Revenues"]["units"]["USD"])["2025-12-31"] == 130
    # With a quarter of the three missing there is nothing to take the year apart by.
    missing = reported([100, 110], 460)["units"]["USD"]
    assert "2025-12-31" not in F._quarterly(missing)
    # Where the year-to-date totals already say what the fourth quarter was, that is what it is, as it
    # always was: the year is taken apart only where nothing else tells. (Nine months here come to
    # five more than the three quarters reported alone; the totals have the last word.)
    told = [*reported([100, 110, 120], 460)["units"]["USD"], _fact("2025-01-01", "2025-09-30", 335)]
    assert F._quarterly(told)["2025-12-31"] == 125


def test_a_series_that_changes_its_tag_is_not_compared_across_the_change():
    # Cost of revenue under one tag until 2025 and under another since: the newer tag is the one read,
    # it has no quarter a year earlier, and so nothing about margins or stock is compared or named.
    facts = _company(STEADY, HALF, inventory=[*[500] * 8, 500, 700, 700])
    series = facts["facts"]["us-gaap"]
    old = series.pop("CostOfRevenue")["units"]["USD"]
    series["CostOfGoodsSold"] = {"units": {"USD": old[:8]}}
    series["CostOfGoodsAndServicesSold"] = {"units": {"USD": old[8:]}}
    trends = F.extract(facts, today=SEEN_ON)["trends"]
    assert trends["quarters"][-1]["gross_margin_pct"] == 50.0
    assert trends["quarters"][-1]["gross_margin_yoy_pp"] is None and not trends["notable"]


# --- how advice aged ----------------------------------------------------------------------------------


def _sessions(first: date, count: int, start: float = 100.0, step: float = 1.0) -> list[list]:
    """``count`` weekday bars from ``first``, each closing ``step`` above the one before."""
    bars, day, close = [], first, start
    while len(bars) < count:
        if day.weekday() < 5:
            bars.append([day.isoformat(), close, close, close, close, 1000])
            close += step
        day += timedelta(days=1)
    return bars


def _eastern(day: str, clock: str) -> datetime:
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=MARKET_TZ)


def test_advice_is_followed_from_the_first_close_after_it_was_written():
    bars = _sessions(date(2026, 3, 2), 30)  # a Monday
    days = [bar[0] for bar in bars]
    assert days[:6] == ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06", "2026-03-09"]
    assert track.first_close(days, _eastern("2026-03-03", "10:15")) == 1  # during the session: its own close
    assert track.first_close(days, _eastern("2026-03-03", "07:00")) == 1  # before the bell: the same
    assert track.first_close(days, _eastern("2026-03-03", "16:30")) == 2  # after it: the next session's
    assert track.first_close(days, _eastern("2026-03-07", "12:00")) == 5  # a Saturday: Monday's
    assert track.first_close(days, _eastern(days[-1], "17:00")) is None  # that close is still to come
    # Today's bar may still be forming: it is no close yet, whatever hour the bars were fetched at.
    assert [bar[0] for bar in track.settled(bars, date(2026, 3, 5))] == days[:3]


def test_a_fixed_span_is_measured_on_one_series_beside_the_benchmark_over_the_same_sessions():
    bars = _sessions(date(2026, 3, 2), 30, start=100, step=2)
    market = _sessions(date(2026, 3, 2), 30, start=400, step=1)
    spans = track.aged(bars, market, _eastern("2026-03-03", "16:30"))
    week = spans[5]
    assert (week["from"], week["to"]) == ("2026-03-04", "2026-03-11")
    assert week["return_pct"] == round((114 / 104 - 1) * 100, 1)
    assert week["benchmark_pct"] == round((407 / 402 - 1) * 100, 1)
    assert week["excess_pct"] == round((114 / 104 - 407 / 402) * 100, 1)
    assert spans[20]["to"] == bars[22][0] and spans[60] is None  # a span that has not run is not guessed
    # A split rewrites every earlier bar of the series, so both ends move together and the return
    # stays what it was; a price written down at the time would have been ten times the series'.
    split = [[day, *(value / 10 for value in prices), volume] for day, *prices, volume in bars]
    assert track.aged(split, market, _eastern("2026-03-03", "16:30"))[5]["return_pct"] == week["return_pct"]
    # No benchmark for those days: the return stands, and nothing is said of how it compares.
    alone = track.aged(bars, [], _eastern("2026-03-03", "16:30"))[5]
    assert alone["return_pct"] == week["return_pct"] and alone["excess_pct"] is None


def test_a_view_held_through_many_analyses_is_counted_once():
    def advice(symbol, direction, excess, sessions=5):
        span = (
            None if excess is None else {"return_pct": excess + 1, "benchmark_pct": 1, "excess_pct": excess}
        )
        return {"symbol": symbol, "direction": direction, "horizons": {sessions: span}}

    ledger = [
        advice("NVDA", 0, 2.0),
        advice("NVDA", 0, 9.0),  # the same view again: not another one
        advice("NVDA", 1, 3.0),  # a new view
        advice("AMD", 2, -1.0),
        advice("NVDA", 2, 8.0),  # still leaning up, more firmly: the view of two rows up
        advice("NVDA", -1, -4.0),
        advice("AMD", 1, None),  # still leaning up
        advice("TSLA", 1, None),  # a view whose week has not run
    ]
    began = track.calls(ledger)
    assert [(row["symbol"], row["direction"]) for row in began] == [
        ("NVDA", 0),
        ("NVDA", 1),
        ("AMD", 2),
        ("NVDA", -1),
        ("TSLA", 1),
    ]
    leaning = track.tally([row for row in began if row["direction"]], 5)
    assert (leaning["count"], leaning["pending"]) == (3, 1)
    assert leaning["average_excess_pct"] == round((3.0 - 1.0 - 4.0) / 3, 1)
    assert (leaning["right"], leaning["leaned"]) == (2, 3)  # up and up 3, down and down 4; up and down 1
    neutral = track.tally([row for row in began if not row["direction"]], 5)
    assert neutral["count"] == 1 and neutral["right"] is None and neutral["leaned"] == 0


# --- what goes on around a stock --------------------------------------------------------------------


def _path(closes: list[float], first: date = date(2025, 1, 2)) -> list[list]:
    """Weekday bars closing at ``closes``."""
    bars, day = [], first
    for close in closes:
        while day.weekday() >= 5:
            day += timedelta(days=1)
        bars.append([day.isoformat(), close, close, close, close, 1000])
        day += timedelta(days=1)
    return bars


def _trend(start: float, daily_pct: float, sessions: int = 260, wobble: float = 0.0) -> list[float]:
    """Closes that compound ``daily_pct`` a day, with a two-day wobble so that returns are not all alike."""
    closes, level = [], start
    for index in range(sessions):
        level *= 1 + (daily_pct + (wobble if index % 2 else -wobble)) / 100
        closes.append(round(level, 4))
    return closes


def test_a_stock_is_read_beside_the_peers_that_have_the_history_for_it():
    own = _path(_trend(100, 0.10, wobble=0.5))
    peers = {
        "UP1": _path(_trend(50, 0.30, wobble=0.5)),
        "UP2": _path(_trend(80, 0.20, wobble=0.5)),
        "DOWN": _path(_trend(60, -0.20, wobble=0.5)),
        "NEW": _path(_trend(30, 0.50, sessions=30, wobble=0.5), first=date(2025, 11, 20)),  # six weeks listed
    }
    view = peers_rules.group(own, peers, asked=[*peers, "GONE"])
    beside = view["peers"]
    assert beside["symbols"] == ["UP1", "UP2", "DOWN", "NEW", "GONE"] and beside["missing"] == ["GONE"]
    assert beside["counted"] == 4
    # Over a month all four can be compared; over a quarter the newcomer cannot, and three remain.
    month = [(1 + rate / 100) ** 21 for rate in (0.30, 0.20, -0.20, 0.50)]
    middle = (sorted(month)[1] + sorted(month)[2]) / 2
    assert beside["excess_pct"]["1m"] == pytest.approx((1.001**21 - middle) * 100, abs=0.2)
    quarter = sorted((1 + rate / 100) ** 63 for rate in (0.30, 0.20, -0.20))[1]
    assert beside["excess_pct"]["3m"] == pytest.approx((1.001**63 - quarter) * 100, abs=0.3)
    # Counted as companies, never as a percentage of four: three are above their fifty-day average,
    # and the one listed six weeks ago has no such average yet.
    assert beside["above_ma50"] == {"count": 2, "of": 3} and beside["above_ma20"] == {"count": 3, "of": 4}
    assert 0.9 < beside["correlation_6m"] <= 1.0  # they wobble on the same days
    assert view["sector"] is None and view["as_of"] == own[-1][0]


def test_two_peers_are_no_group_and_a_sector_fund_alone_still_says_something():
    own = _path(_trend(100, 0.10))
    pair = {"A": _path(_trend(50, 0.3)), "B": _path(_trend(50, -0.3))}
    view = peers_rules.group(own, pair, sector=("SMH", _path(_trend(200, -0.10))), sector_by="reader")
    assert view["peers"]["excess_pct"] == {"5d": None, "1m": None, "3m": None}
    assert view["peers"]["above_ma50"] is None and view["peers"]["correlation_6m"] is None
    sector = view["sector"]
    assert sector["symbol"] == "SMH" and sector["chosen_by"] == "reader"
    assert sector["excess_pct"]["1m"] == pytest.approx((1.001**21 - 0.999**21) * 100, abs=0.1)
    assert sector["vs_ma50_pct"] < 0 and sector["trend"] == "下降趋势"
    assert peers_rules.group(own, {}) is None  # nothing named, no sector: nothing to say


def test_what_has_no_bar_on_the_stocks_last_day_is_left_out_and_never_counted_at_an_old_close():
    own = _path(_trend(100, 0.10, wobble=0.5))
    day, before = own[-1][0], own[-2][0]
    later = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    halted = _path(_trend(70, -0.60, wobble=0.5))[:-1]  # did not trade on the stock's last day
    ahead = [
        *_path(_trend(40, 0.20, wobble=0.5)),
        [later, 99.0, 99.0, 99.0, 99.0, 1000],
    ]  # a day the stock lacks
    peers = {
        "UP1": _path(_trend(50, 0.30, wobble=0.5)),
        "UP2": _path(_trend(80, 0.20, wobble=0.5)),
        "DOWN": _path(_trend(60, -0.20, wobble=0.5)),
        "HALTED": halted,
        "AHEAD": ahead,
    }
    stale_fund = _path(_trend(200, -0.10))[:-3]  # its bars did not come for three days
    view = peers_rules.group(own, peers, asked=list(peers), sector=("SMH", stale_fund))
    # Said to be missing, not counted where it last closed; the one that runs ahead is read as of the day.
    assert view["as_of"] == day and view["peers"]["missing"] == ["HALTED"] and view["peers"]["counted"] == 4
    assert view["peers"]["above_ma50"] == {"count": 3, "of": 4}
    assert view["sector"] is None  # nothing is read off a fund that stops short of the day
    assert peers_rules.at_day(own, day) is own and peers_rules.at_day(halted, day) == []
    assert peers_rules.at_day(ahead, day)[-1][0] == day and peers_rules.at_day([], day) == []

    # One day's move is set beside the same day's: both sessions, and none between them.
    assert peers_rules.last_move(own, day, before) == pytest.approx((own[-1][4] / own[-2][4] - 1) * 100)
    assert peers_rules.last_move(halted, day, before) is None
    assert peers_rules.last_move([*own[:-2], own[-1]], day, before) is None  # two days' move is another move
    assert peers_rules.last_move(ahead, day, before) == pytest.approx((ahead[-2][4] / ahead[-3][4] - 1) * 100)

    # The market's funds are read as of one day, the latest any has: one that stops short is left out,
    # and with it what would have been read off it.
    funds = {
        "SPY": _path(_trend(400, 0.08)),
        "QQQ": _path(_trend(350, 0.10)),
        "IWM": _path(_trend(200, -0.05))[:-2],
        "RSP": _path(_trend(150, 0.02))[:-1],
        "HYG": _path(_trend(80, -0.02)),
        "IEI": _path(_trend(110, 0.01)),
    }
    market = peers_rules.backdrop(funds)
    assert market["as_of"] == day and [index["symbol"] for index in market["indexes"]] == ["SPY", "QQQ"]
    assert "equal_vs_cap_pct" not in market and "small_vs_large_pct" not in market
    assert "credit_vs_treasuries_pct" in market

    # A last session is read as how things stand only while it is the weekday before, or the one
    # before that where a holiday lies between: older, the bars did not come.
    assert peers_rules.fresh("2026-12-04", date(2026, 12, 6))  # Friday's close, read on Sunday
    assert peers_rules.fresh("2026-12-04", date(2026, 12, 7))  # and on Monday before the open
    assert peers_rules.fresh("2026-12-04", date(2026, 12, 8))  # and on Tuesday, were Monday a holiday
    assert not peers_rules.fresh("2026-12-03", date(2026, 12, 8))
    assert not peers_rules.fresh("2026-11-27", date(2026, 12, 7)) and not peers_rules.fresh(
        None, date.today()
    )


def test_a_days_move_is_the_groups_or_the_stocks_own_only_where_that_can_be_told():
    shared = peers_rules.shared_move(-6.0, -2.5, [-4.0, -5.0, -1.0, 0.5])
    assert shared["shared"] is True and shared["peers_same_way"] == {"count": 3, "of": 4}
    assert shared["peers_median_pct"] == -2.5
    # The sector barely moved and the peers went both ways: the fall is its own.
    assert peers_rules.shared_move(-6.0, -0.4, [1.0, -0.5, 0.8, -1.2])["shared"] is False
    # Peers alone can say so, where there are four and three in four went the same way far enough.
    assert peers_rules.shared_move(8.0, None, [5.0, 4.0, 3.0, -1.0])["shared"] is True
    assert peers_rules.shared_move(8.0, None, [5.0, 4.0, 3.0])["shared"] is None  # three are too few to say
    assert peers_rules.shared_move(8.0, None, [])["shared"] is None  # nothing to set it beside: not "alone"
    quiet = peers_rules.shared_move(0.8, 0.5, [0.2, 0.9, 1.0, 0.4])
    assert quiet["shared"] is None and quiet["own_pct"] == 0.8  # a quiet day needs no explaining
    assert peers_rules.shared_move(None, 1.0, [1.0]) is None


def test_the_sector_of_a_filing_code_and_the_names_a_reader_gives():
    assert peers_rules.sector_etf("3674") == "SMH" and peers_rules.sector_etf(3711) == "XLY"
    assert peers_rules.sector_etf("7372") == "IGV" and peers_rules.sector_etf("7370") == "XLK"
    assert peers_rules.sector_etf("2834") == "XLV" and peers_rules.sector_etf("2819") == "XLB"
    assert peers_rules.sector_etf("6324") == "XLV" and peers_rules.sector_etf("6311") == "XLF"
    # A trust that holds a commodity, a shell, a code nobody gave: no sector, and none is made up.
    assert peers_rules.sector_etf("6221") is None and peers_rules.sector_etf("6770") is None
    assert peers_rules.sector_etf("") is None and peers_rules.sector_etf(None) is None
    assert peers_rules.named([" amd ", "AVGO", "amd", "NVDA", "brk.b"], "NVDA") == ["AMD", "AVGO", "BRK.B"]
    with pytest.raises(ValueError, match="A M D"):
        peers_rules.named(["A M D"], "NVDA")
    with pytest.raises(ValueError, match="9"):
        peers_rules.named([f"P{index}" for index in range(9)], "NVDA")


def test_the_market_is_read_off_a_handful_of_funds_and_what_is_missing_is_left_out():
    bars = {
        "SPY": _path(_trend(400, 0.08)),
        "QQQ": _path(_trend(350, 0.10)),
        "IWM": _path(_trend(200, -0.05)),
        "RSP": _path(_trend(150, 0.02)),
        "HYG": _path(_trend(80, -0.02)),
    }
    market = peers_rules.backdrop(bars)
    assert [index["symbol"] for index in market["indexes"]] == ["SPY", "QQQ", "IWM"]
    assert market["indexes"][0]["trend"] == "上升趋势" and market["indexes"][2]["vs_ma50_pct"] < 0
    # Every stock counted alike has lagged the index as it is weighted: a few large ones carry it.
    assert market["equal_vs_cap_pct"]["1m"] == pytest.approx((1.0002**21 - 1.0008**21) * 100, abs=0.1)
    assert market["small_vs_large_pct"]["3m"] < 0 and set(market["equal_vs_cap_pct"]) == {"1m", "3m"}
    assert "credit_vs_treasuries_pct" not in market  # no bars for the Treasuries: no spread is invented
    assert peers_rules.backdrop({}) is None


# --- the days a stock went its own way, and how it answered its results --------------------------------


def test_a_move_is_large_only_after_the_markets_own_day_is_taken_out():
    market = _trend(400, 0.05, wobble=0.6)
    own = [close / 4 for close in _trend(400, 0.05, wobble=0.9)]
    own[-10:] = [close * 1.09 for close in own[-10:]]  # up nine percent on one day, and it stays there
    market[-3:] = [close * 0.95 for close in market[-3:]]  # the whole market down five, the stock with it
    own[-3:] = [close * 0.95 for close in own[-3:]]
    bars, benchmark = _path(own), _path(market)
    moves = large_moves(bars, benchmark)
    assert [move["day"] for move in moves] == [
        bars[-10][0]
    ]  # the day of its own; not the day everything fell
    jump = moves[0]
    assert jump["previous"] == bars[-11][0] and jump["excess_pct"] == pytest.approx(9.0, abs=1.5)
    assert jump["sigmas"] > 2.5 and jump["change_pct"] > 8 and jump["volume_ratio"] == 1.0
    assert large_moves(bars[:20], benchmark) == []  # too few days to know what a usual one is


def test_results_out_before_the_close_are_answered_that_day_and_after_it_the_next():
    bars = _sessions(date(2026, 3, 2), 200)
    days = [bar[0] for bar in bars]
    at = days.index("2026-05-06")  # a Wednesday

    def stamp(clock: str) -> str:
        return iso(_eastern("2026-05-06", clock))

    assert reaction_day(days, parse_iso(stamp("07:00"))) == at  # before the bell
    assert reaction_day(days, parse_iso(stamp("12:00"))) == at  # during the session
    assert reaction_day(days, parse_iso(stamp("17:45"))) == at + 1  # after the close: tomorrow's session
    assert reaction_day(days, parse_iso(iso(_eastern("2026-05-09", "09:00")))) == at + 3  # a Saturday: Monday
    assert reaction_day(days, parse_iso("2030-01-01T00:00:00Z")) is None

    bars[at + 1][4] = bars[at][4] * 1.10  # the day after: up ten percent on the close before
    reported = [stamp("17:45"), iso(_eastern("2026-05-12", "17:00")), iso(_eastern("2026-08-05", "08:00"))]
    reactions = earnings_reactions(bars, reported)
    # The filing a few days after the first is the same results amended, and is not counted twice.
    assert [move["day"] for move in reactions["moves"]] == ["2026-08-05", "2026-05-07"]
    # Three weeks apart are two disclosures - deliveries, then earnings - and the market answered each.
    apart = earnings_reactions(bars, [stamp("17:45"), iso(_eastern("2026-05-27", "17:00"))])
    assert [move["day"] for move in apart["moves"]] == ["2026-05-28", "2026-05-07"]
    assert reactions["moves"][1]["change_pct"] == 10.0 and reactions["count"] == 2
    assert reactions["largest_abs_pct"] == 10.0 and reactions["up"] == 2
    assert earnings_reactions(bars, []) is None


def test_a_move_is_told_apart_by_whether_anything_was_made_public_before_it():
    def move(day: str, previous: str) -> dict:
        return {"day": day, "previous": previous, "change_pct": -8.0, "excess_pct": -7.0, "sigmas": -4.0}

    moves = [
        move("2026-05-07", "2026-05-06"),
        move("2026-04-21", "2026-04-20"),
        move("2026-04-10", "2026-04-09"),
        move("2026-02-03", "2026-02-02"),
    ]
    told = explained(
        moves,
        disclosures=[{"at": iso(_eastern("2026-05-06", "16:20")), "what": "SEC 8-K：披露经营业绩"}],
        news=[
            {
                "published_at": iso(_eastern("2026-04-21", "09:10")),
                "importance": 80,
                "title": "T",
                "summary_zh": "被调查",
            },
            {
                "published_at": iso(_eastern("2026-04-10", "10:00")),
                "importance": 30,
                "title": "小事",
                "summary_zh": "",
            },
            {
                "published_at": iso(_eastern("2026-04-10", "16:30")),
                "importance": 90,
                "title": "收盘后",
                "summary_zh": "",
            },
        ],
        covered_from=iso(_eastern("2026-03-01", "00:00")),
    )
    # A filing after yesterday's close, a material story this morning: found, and named.
    assert [(row["disclosure"], row["what"]) for row in told[:2]] == [
        ("found", "SEC 8-K：披露经营业绩"),
        ("found", "被调查"),
    ]
    # A minor story, and one out after that day's close: nothing found - which is not "nothing happened".
    assert (told[2]["disclosure"], told[2]["what"]) == ("none_found", None)
    # Before this stock's news was collected at all, nobody can say either way.
    assert told[3]["disclosure"] == "unknown"
    assert all(row["excess_pct"] == -7.0 for row in told)  # the figures are carried through as they were


def test_multiyear_price_returns_name_the_observed_period_and_leave_short_histories_blank(demo_bars):
    bars = demo_bars["NVDA"]
    for observed in (bars, bars[-(3 * 252) :]):
        report = market_metrics(observed)
        assert report["history_from"] == observed[0][0]
        for years in (2, 3, 5):
            key, size = f"{years}y", years * 252
            if len(observed) <= size:
                assert report["return_from"][key] is report["returns_pct"][key] is None
            else:
                past = observed[-1 - size]
                assert report["return_from"][key] == past[0]
                assert report["returns_pct"][key] == round((observed[-1][4] / past[4] - 1) * 100, 1)
