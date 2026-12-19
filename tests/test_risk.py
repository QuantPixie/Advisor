"""The account under stress, the budget that holds a ceiling, and a position the morning after an event."""

import math
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_overlays import listed
from test_rules import CALM, GRADE_A, MARKET
from test_service import a_plan_for, asking, config, planned
from test_service import engine as engine

from advisor import riskbook
from advisor.analyst import apply_guardrails
from advisor.analytics import alternatives, stress, valuation
from advisor.analytics import plan as plan_rules
from advisor.analytics.options import term
from advisor.api import create_app
from advisor.engine import Engine
from advisor.tuning import DEFAULTS
from advisor.util import MARKET_TZ, utcnow

TODAY = date(2026, 12, 1)
EVENT = date(2026, 12, 9)
NEAR, MONTH, FAR = "2026-12-11", "2026-12-31", "2027-01-15"
SPOT = 160.0


def quoted(kind: str, strike: float, expiry: str, vol: float, width: float = 0.10) -> dict:
    """A contract quoted around what the model gives it at ``vol``, ``width`` wide, with that volatility."""
    years = (date.fromisoformat(expiry) - TODAY).days / valuation.YEAR
    worth = valuation.price(kind, spot=SPOT, strike=strike, years=years, vol=vol)
    return listed(kind, strike, round(worth - width / 2, 2), round(worth + width / 2, 2), expiry, iv=vol)


# The expiry right after the event is dear; the two further out are cheaper: an event premium.
CHAIN = [
    quoted(kind, strike, expiry, vol)
    for expiry, vol in ((NEAR, 0.90), (MONTH, 0.60), (FAR, 0.52))
    for kind in ("put", "call")
    for strike in (140.0, 150.0, 160.0, 170.0, 180.0)
]


def test_the_model_gives_a_quote_back_and_says_nothing_of_a_price_with_no_time_in_it():
    """An option before its expiry is valued by a model read off its own quote, so that today's
    price comes back exactly; a price at or under what exercising pays says nothing of volatility."""
    years = 30 / valuation.YEAR
    worth = valuation.price("put", spot=160, strike=150, years=years, vol=0.6)
    assert valuation.implied("put", spot=160, strike=150, years=years, premium=worth) == pytest.approx(
        0.6, 1e-6
    )
    call = valuation.price("call", spot=160, strike=150, years=years, vol=0.6)
    assert call - worth == pytest.approx(
        10.0
    )  # no interest, no dividend: a call less a put is the stock less the strike
    assert (
        valuation.price("put", spot=140, strike=150, years=0, vol=0.6) == 10.0
    )  # no time left: what exercising pays
    assert valuation.implied("put", spot=140, strike=150, years=years, premium=10.0) is None
    assert valuation.implied("call", spot=160, strike=150, years=0, premium=12.0) is None
    row = quoted("put", 150.0, MONTH, 0.6)
    assert valuation.quoted_vol(row, spot=SPOT, today=TODAY)[1] == "quote"
    assert valuation.quoted_vol(row | {"bid": None}, spot=SPOT, today=TODAY) == (0.6, "chain")
    assert valuation.quoted_vol(row | {"bid": None, "iv": None}, spot=SPOT, today=TODAY) == (None, None)


def test_an_events_premium_is_read_off_two_expiries_and_is_gone_the_morning_after():
    """What the market charges for one event is read off the first expiry after it and one a week
    or more further out. Afterwards that part of the volatility is gone - never below the everyday
    level, never above today's - and where the chain shows no premium nothing is taken to fall."""
    structure = term(CHAIN, SPOT, TODAY)
    premium = valuation.event_premium(structure, event_days=(EVENT - TODAY).days)
    assert premium["front"] == NEAR and premium["back"] == MONTH
    assert 0.3 < premium["base_vol"] < 0.6 and premium["move_pct"] > 5
    after = valuation.vol_after(0.90, days=10, elapsed=9, premium=premium)
    assert premium["base_vol"] <= after < 0.90
    assert valuation.vol_after(0.90, days=10, elapsed=9, premium=None) == 0.90
    assert (
        valuation.vol_after(0.30, days=30, elapsed=9, premium=premium) == 0.30
    )  # under the everyday level already
    flat = [
        {"expiry": NEAR, "days": 10, "atm_iv_pct": 50.0},
        {"expiry": MONTH, "days": 30, "atm_iv_pct": 50.0},
    ]
    assert valuation.event_premium(flat, event_days=8) is None  # no expiry is dearer for the event
    assert valuation.event_premium(structure[:1], event_days=8) is None  # nothing to read it against
    assert valuation.event_premium(structure, event_days=400) is None  # no expiry outlives it


def test_a_put_bought_for_an_event_can_lose_on_a_fall_once_the_premium_is_gone():
    """The morning after, a position is its shares and its options with time still in them. The
    event's premium is gone from the volatility, getting out costs half the spread a leg, and a
    wider spread costs more: three figures for every case, and a leg that cannot be valued leaves
    no option figure at all."""
    premium = valuation.event_premium(term(CHAIN, SPOT, TODAY), event_days=(EVENT - TODAY).days)
    put = next(
        row for row in CHAIN if row["kind"] == "put" and row["strike"] == 150.0 and row["expiry"] == NEAR
    )
    leg = {key: put[key] for key in ("kind", "strike", "expiry", "bid", "ask", "iv")} | {
        "contract": put["symbol"],
        "contracts": 1,
        "entry": put["ask"],
    }
    cases = [{"key": "down", "label": "跌", "price": 155.0}, {"key": "flat", "label": "平", "price": 160.0}]
    valued = valuation.after_event(
        shares=0,
        legs=[leg],
        spot=SPOT,
        cases=cases,
        today=TODAY,
        horizon=EVENT + timedelta(days=1),
        premium=premium,
    )
    down, flat = valued["cases"]
    assert down["total"] < 0 and flat["total"] < down["total"]  # the stock fell and the put still lost money
    assert down["total_iv_unchanged"] > down["total"]  # with the volatility as it was it would be worth more
    assert down["total_wide_spread"] <= down["total"]  # and getting out through a wider spread costs more
    assert flat["total"] >= -put["ask"] * 100 - 0.01  # never more than was paid
    assert (
        valued["legs"][0]["iv_after_pct"] < valued["legs"][0]["iv_pct"]
        and valued["legs"][0]["days_left"] == 1
    )
    # Legs of different expiries are valued on the same morning, each with the time it has left.
    later = next(
        row for row in CHAIN if row["kind"] == "put" and row["strike"] == 150.0 and row["expiry"] == MONTH
    )
    held = {key: later[key] for key in ("kind", "strike", "expiry", "bid", "ask", "iv")} | {
        "contract": later["symbol"],
        "contracts": -1,
        "mark": (later["bid"] + later["ask"]) / 2,
    }
    both = valuation.after_event(
        shares=100,
        legs=[leg, held],
        spot=SPOT,
        cases=cases,
        today=TODAY,
        horizon=EVENT + timedelta(days=1),
        premium=premium,
    )
    assert [row["days_left"] for row in both["legs"]] == [1, 21] and both["cases"][0]["total"] is not None
    # One that expires before the morning after, or has neither quote nor volatility, is named,
    # and nothing is summed.
    for changes, why in (
        ({"expiry": "2026-12-04"}, "expires_first"),
        ({"bid": None, "iv": None}, "volatility"),
    ):
        unknown = valuation.after_event(
            shares=100,
            legs=[leg | changes],
            spot=SPOT,
            cases=cases,
            today=TODAY,
            horizon=EVENT + timedelta(days=1),
            premium=premium,
        )
        assert unknown["missing"][0]["issue"] == why
        assert unknown["cases"][0]["total"] is None and unknown["cases"][0]["stock"] == -500.0


def test_a_stop_is_filled_where_an_event_opens_the_stock_and_a_dip_takes_it_out_for_good():
    """Through an event a stop fills where the stock opens, not at the stop; a fall that only trades
    through it fills at the stop, less slippage, and has no part in the way back."""
    shown = alternatives.cases(spot=100.0, move_pct=8.0)
    assert [case["key"] for case in shown] == ["up", "flat", "down", "dip"]
    assert shown[2]["price"] == 92.0 and shown[3] | {"label": ""} == {
        "key": "dip", "label": "", "price": 100.0, "low": 90.0, "from": "assumed"
    }  # fmt: skip
    assert alternatives.cases(spot=100.0, move_pct=None)[0]["from"] == "assumed"
    told = [{"key": "a", "label": "超预期", "probability": 40, "price_low": 104, "price_high": 112}]
    assert alternatives.cases(spot=100.0, move_pct=8.0, outcomes=told)[-1]["price"] == 108.0
    terms = {"shares": 10, "spot": 100.0, "slippage_pct": 1.0}
    assert alternatives.stock_change(shown[2], stop=95.0, **terms) == (
        pytest.approx(-89.2),
        True,
    )  # the open, not 95
    assert alternatives.stock_change(shown[3], stop=95.0, **terms) == (
        pytest.approx(-59.5),
        True,
    )  # the stop, then gone
    assert alternatives.stock_change(shown[3], stop=85.0, **terms) == (
        0.0,
        False,
    )  # a stop under the dip sat through it
    assert alternatives.stock_change(shown[3], stop=None, **terms) == (0.0, False)
    assert alternatives.stock_change(shown[0], stop=95.0, **terms) == (pytest.approx(80.0), False)


def test_every_way_through_an_event_is_sized_to_lose_the_same_money_and_says_how_it_differs_from_an_order():
    """Shares, fewer shares, shares under a put, a call, a call spread and cash, each sized by the
    one loss it cannot exceed, in whole shares and whole contracts and never rounded up; what the
    budget does not reach is said, and a call spread is there to be compared, never to be sent."""
    structure = term(CHAIN, SPOT, TODAY)
    premium = valuation.event_premium(structure, event_days=(EVENT - TODAY).days)
    shown = alternatives.cases(spot=SPOT, move_pct=premium["move_pct"])
    terms = dict(today=TODAY, spot=SPOT, stop=150.0, shown=shown, horizon=EVENT + timedelta(days=1))
    terms |= dict(premium=premium, event_day=EVENT, level=2, buying_power=50_000.0, slippage_pct=1.0)
    compared = alternatives.equal_risk(CHAIN, budget=3_000.0, held=400.0, **terms)
    ways = {way["key"]: way for way in compared["ways"]}
    assert list(ways) == ["cash", "stock", "reduce", "protective_put", "long_call", "call_spread"]
    floor = compared["level"]
    assert floor == min(150.0, shown[2]["price"]) and compared["expiry"] == NEAR
    assert ways["stock"]["shares"] == int(3_000 / (SPOT - floor * 0.99))
    assert ways["stock"]["bounded"] is False
    assert min(row["total"] for row in ways["stock"]["after"]) >= -3_000.01
    assert ways["reduce"]["sells_now"] == 400 - ways["stock"]["shares"]
    put = ways["protective_put"]
    each = (SPOT - put["legs"][0]["strike"] + put["legs"][0]["ask"]) * 100
    assert put["contracts"] == int(3_000 // each) and put["shares"] == put["contracts"] * 100
    assert put["max_loss"] <= 3_000 and put["unused"] == pytest.approx(3_000 - put["max_loss"])
    assert min(row["total"] for row in put["expiry"]) >= -put["max_loss"] - 0.01  # the floor holds at expiry
    call = ways["long_call"]
    assert call["contracts"] == int(3_000 // (call["legs"][0]["ask"] * 100)) and call["eligible"]
    assert all(row["total"] >= -call["max_loss"] - 0.01 for row in call["after"])
    assert ways["call_spread"]["order"] == "research" and "eligible" not in ways["call_spread"]
    assert ways["cash"]["after"][0]["total"] == 0.0
    # The dip takes out the stop and nothing else: shares under a put and a call sit through it.
    assert "dip" in ways["stock"]["stopped_in"] and ways["stock"]["after"][3]["total"] < 0
    assert put["stopped_in"] == [] and put["after"][3]["stock"] == 0.0
    assert len(compared["differences"]) == 5
    # A budget short of one contract says what one would take, and rounds nothing up.
    small = {way["key"]: way for way in alternatives.equal_risk(CHAIN, budget=200.0, **terms)["ways"]}
    assert small["long_call"]["short"] and small["long_call"]["contracts"] == 0
    assert small["long_call"]["one_takes"] > 200 and "reduce" not in small
    # Without a chain only shares and cash are compared, and the answer says so.
    bare = alternatives.equal_risk([], budget=3_000.0, **terms)
    assert [way["key"] for way in bare["ways"]] == ["cash", "stock"] and bare["unlisted"]


def test_the_put_that_could_have_stood_in_for_a_stop_is_recorded_as_it_was_quoted():
    """For a record made when a stop's price comes: the put the card would offer, with its bid and
    ask as listed and no price of a model's, and whether it is struck where it could answer for the stop."""
    chain = [
        row | {"plan_quote": {"quote_at": "2026-12-01T15:00:00Z", "quote_feed": "opra"}} for row in CHAIN
    ]
    quote = alternatives.protective_quote(chain, spot=SPOT, stop=145.0, today=TODAY, after=EVENT)
    listed_put = next(row for row in chain if row["symbol"] == quote["contract"])
    assert (quote["expiry"], quote["strike"]) == (NEAR, 150.0)
    assert (quote["bid"], quote["ask"]) == (listed_put["bid"], listed_put["ask"])
    assert quote["cost_per_share"] == listed_put["ask"] and quote["quote_at"] == "2026-12-01T15:00:00Z"
    assert quote["worst_per_share"] == round(SPOT - 150.0 + listed_put["ask"], 2) and quote["stands_in"]
    assert not alternatives.protective_quote(chain, spot=SPOT, stop=155.0, today=TODAY, after=EVENT)[
        "stands_in"
    ]
    assert alternatives.protective_quote([], spot=SPOT, stop=145.0, today=TODAY) is None


def line(symbol: str, shares: float, price: float, stop: float | None, **more) -> dict:
    return {"symbol": symbol, "shares": shares, "price": price, "stop": stop} | more


def test_the_accounts_stress_adds_up_part_by_part_and_names_what_it_could_not_value():
    """Every stop reached at once, a gap under each, each sale a little worse, the buys that were
    waiting filled on the way down and the puts sold paid for: each a figure of its own, the parts
    adding up to the total, and whatever was assumed or left out named instead of counted as nothing."""
    put = {"kind": "put", "strike": 95.0, "contracts": 1.0, "expiry": NEAR, "price": 2.0}
    sold = {"kind": "put", "strike": 45.0, "contracts": -2.0, "expiry": NEAR, "price": 1.0}
    rows = [
        line("AAA", 100, 100.0, 90.0, group="XLK"),
        line("BBB", 200, 100.0, 90.0, group="XLK", options=[put]),  # a hundred shares under a put
        line("CCC", 50, 40.0, None),  # no plan: an assumed fall
        line("DDD", 0, 50.0, 45.0, options=[sold]),  # puts sold, nothing held
        line(
            "EEE",
            10,
            20.0,
            18.0,
            buys=[
                {"shares": 100, "price": 19.0, "source": "working"},  # fills on the way down
                {"shares": 100, "price": 15.0, "source": "standing"},  # waits under the gap: not filled
                {"shares": 50, "price": 18.5, "source": "planned"},  # no commitment: kept apart
                {"shares": None, "price": 19.0, "source": "working"},
            ],
        ),
        line("FFF", 100, 30.0, 27.0, settling=True),
        line("HHH", -30, 10.0, None),  # sold short: no part of a fall
        line("GGG", 100, 30.0, 27.0, options=[put, put | {"expiry": MONTH}]),  # two expiries: stock only
    ]
    result = stress.portfolio(rows, equity=100_000.0, budget_pct=1.5, today=TODAY, policy=DEFAULTS)
    parts = {part["key"]: part["amount"] for part in result["components"]}
    by = {row["symbol"]: row for row in result["by_symbol"]}
    assert by["AAA"]["stop_loss"] == -1000.0 and by["AAA"]["gap"] == -900.0 and by["AAA"]["slippage"] == -81.0
    # The put pays under its strike: at the stop 500 less the 200 it stands at, and the whole gap
    # for its shares.
    assert by["BBB"]["stop_loss"] == -2000.0 + 500.0 - 200.0 and by["BBB"]["gap"] == -1800.0 + 900.0
    assert by["BBB"]["slippage"] == -81.0  # the hundred shares no put answers for
    assert by["CCC"]["assumed_stop"] and by["CCC"]["stop_loss"] == -400.0 and by["CCC"]["slippage"] == 0.0
    assert by["DDD"]["assignment"] == -(45.0 - 40.5) * 200 + 200.0 and by["DDD"]["stop_loss"] == 0.0
    assert by["EEE"]["pending_buys"] == round((16.2 - 19.0) * 100, 2) and by["EEE"]["planned"] == -115.0
    assert by["FFF"]["total"] == 0.0 and by["GGG"]["stop_loss"] == -300.0  # in doubt: listed, not counted
    assert sum(parts.values()) == pytest.approx(result["total"]["amount"])
    assert result["total"]["amount"] == pytest.approx(sum(row["total"] for row in by.values()))
    assert result["with_planned"]["amount"] == pytest.approx(result["total"]["amount"] - 115.0)
    assert {(gap["symbol"], gap["what"]) for gap in result["missing"]} == {
        ("CCC", "stop"), ("EEE", "orders"), ("FFF", "settlement"),
        ("HHH", "short"), ("GGG", "options")
    }  # fmt: skip
    assert result["over"] == ["BBB"]  # 1.7% of the account at its stop, against 1.5%
    together = result["by_group"][0]
    assert together["group"] == "XLK" and together["symbols"] == ["AAA", "BBB"]
    assert (
        result["budget"]["amount"] is None and result["budget"]["room_pct"] is None
    )  # none set: nothing held to it
    held_to = stress.portfolio(
        rows,
        equity=100_000.0,
        budget_pct=1.5,
        today=TODAY,
        policy=DEFAULTS | {"stress_portfolio_budget_pct": 5.0},
    )
    assert held_to["budget"]["excess"] == pytest.approx(-held_to["total"]["amount"] - 5_000.0)
    assert held_to["budget"]["room_pct"] == 0.0
    for incomplete, equity in ((rows[-1:], 100_000), (rows[:1], None)):
        result = stress.portfolio(
            incomplete,
            equity=equity,
            budget_pct=1.5,
            today=TODAY,
            policy=DEFAULTS | {"stress_portfolio_budget_pct": 50.0},
        )
        assert result["budget"]["incomplete"] and result["budget"]["room_pct"] == 0.0
    roomy = stress.portfolio(
        rows[:1],
        equity=100_000.0,
        budget_pct=1.5,
        today=TODAY,
        policy=DEFAULTS | {"stress_portfolio_budget_pct": 5.0},
    )
    assert roomy["budget"]["excess"] == 0.0 and roomy["budget"]["room_pct"] == 3.01  # 3.019
    unknown = stress.portfolio(rows[:1], equity=None, budget_pct=1.5, today=TODAY, policy=DEFAULTS)
    assert unknown["total"]["pct_of_equity"] is None and unknown["missing"][0]["what"] == "equity"


def test_a_tranche_an_order_is_already_placed_for_is_counted_once():
    """An order working at the broker or confirmed in advance for a tranche is that tranche: of the
    plan's tranches only the shares neither is for are still merely planned, from the dearest down."""
    working = [
        {"symbol": "NVDA", "side": "buy", "status": "new", "shares": 30, "filled": 10, "limit_price": 98.0},
        {
            "symbol": "NVDA",
            "side": "buy",
            "status": "filled",
            "shares": 30,
            "filled": 30,
            "limit_price": 99.0,
        },
        {"symbol": "NVDA", "side": "sell", "status": "new", "shares": 5, "limit_price": 120.0},
        {"symbol": "AMD", "side": "buy", "status": "new", "shares": 7, "limit_price": 50.0},
    ]
    exposure = {
        "standing": [{"step_id": "entry-2", "shares": 15, "price": 94.0}],
        "entries": [
            {"id": "entry-3", "shares": 12, "price": 90.0},
            {"id": "entry-1", "shares": 20, "price": 98.0},
            {"id": "entry-2", "shares": 20, "price": 94.0},
        ],
    }
    assert riskbook._buys("NVDA", working, exposure) == [
        {"shares": 20.0, "price": 98.0, "source": "working"},
        {"step_id": "entry-2", "shares": 15, "price": 94.0, "source": "standing"},
        {"shares": 5.0, "price": 94.0, "source": "planned"},  # 20 + 20 planned, 35 of them spoken for
        {"shares": 12, "price": 90.0, "source": "planned"},
    ]
    assert riskbook._buys("TSLA", working, None) == []


def test_a_ceiling_through_an_events_gap_is_the_readers_choice_and_a_holding_is_measured_from_its_price():
    """A stop is measured from the dearest price paid, and shares already held stand at today's.
    Sizing a plan that waits for an event through the gap and the slippage as well is switched on by
    the reader, and makes the same stop a longer way down."""
    plan = {"stop": {"price": 85.0}, "entries": [{"price": 98.0}, {"price": 94.0}]}
    assert plan_rules.at_risk_pct(plan, price=110.0) == 13.27  # from the dearest tranche
    assert plan_rules.at_risk_pct(plan, price=110.0, held=True) == 22.73  # the holding has further to fall
    assert plan_rules.at_risk_pct(plan, price=90.0, held=True) == 13.27
    assert stress.effective_stop_pct(10.0, gap_pct=10.0, slippage_pct=1.0) == 19.81
    assert stress.effective_stop_pct(None, gap_pct=10.0, slippage_pct=1.0) is None


def test_the_guardrails_hold_a_new_plans_ceiling_to_the_budgets_and_through_a_gap_only_at_the_readers_word():
    """The ceiling an advisory is written with: held to the budget at the stop, to what the budget for
    the whole account leaves, measured from today's price for a holder - and through an event's gap
    and slippage only where the reader switched that on and the plan waits for a dated event."""
    later = (utcnow() + timedelta(days=3)).astimezone(MARKET_TZ)
    hearing = asking(f"{later:%Y-%m-%d %H:%M}", "听证会", "监管是否认定违规？", "减仓一半", "持有过听证")

    def judged(said, tuning: dict | None = None, holding: bool = False, **exposure) -> dict:
        base = {
            "position": None,
            "equity": 50_000.0,
            "budget_pct": 5.0,
            "options": [],
            "position_max_pct": 60.0,
        }
        return apply_guardrails(
            said,
            signals=CALM,
            holdability=GRADE_A,
            market=MARKET | {"price": 100.0},
            previous=None,
            holding=holding,
            exposure=base | exposure,
            tuning=tuning,
        )

    def held_to(at_risk: float, allowed: float = 5.0) -> float:
        return math.floor(allowed / at_risk * 1000) / 10

    quiet, waiting = planned(100.0), planned(100.0, [hearing])
    paid = plan_rules.at_risk_pct(judged(quiet)["plan"], price=100.0)  # 98 down to 85
    assert judged(quiet)["position_cap_pct"] == held_to(paid)
    assert judged(quiet)["position_cap_basis"]["held_to_budget"]
    assert judged(quiet, portfolio_room_pct=2.0)["position_cap_pct"] == held_to(paid, 2.0)
    assert judged(quiet, portfolio_room_pct=0.0)["position_cap_pct"] == 0.0  # the account's budget is spent
    held = judged(quiet, holding=True)  # the shares held stand at 100, above every tranche
    assert held["position_cap_basis"]["at_risk_pct"] == 15.0 and held["position_cap_pct"] == held_to(15.0)
    # Through the gap: the reader's switch, and a plan that waits for a dated event. Either alone
    # changes nothing.
    switched = DEFAULTS | {"stress_sizing": 1}
    assert judged(waiting)["position_cap_pct"] == judged(quiet, switched)["position_cap_pct"] == held_to(paid)
    through = judged(waiting, switched)
    gapped = stress.effective_stop_pct(paid, gap_pct=10.0, slippage_pct=1.0)
    assert (
        through["position_cap_basis"]["through_gap"]
        and through["position_cap_basis"]["at_risk_pct"] == gapped
    )
    assert through["position_cap_pct"] == held_to(gapped) < held_to(paid)


async def test_a_plan_past_the_budget_says_by_how_much_and_whose_doing_it_is(engine: Engine):
    """The size the reader asked for stays theirs: a plan whose stop costs more than the budget for
    one stock says so, how much of it the rule's own size accounts for, and changes no order."""
    await a_plan_for(engine)
    view = engine.planner.view("NVDA", engine.research.position(engine.store.watch("NVDA"), None))
    risk = view["budget"]["risk"]
    assert risk["budget_pct"] == 5.0 and risk["at_stop"] < 0
    engine.settings.update({"plan": {"risk_budget_pct": 0.5}})
    tight = engine.planner.view("NVDA", engine.research.position(engine.store.watch("NVDA"), None))["budget"][
        "risk"
    ]
    assert tight["over"] and tight["excess"] == pytest.approx(-tight["at_stop"] - tight["budget"], abs=0.02)
    assert tight["rule_excess"] == tight["excess"]  # no multiple was asked for: the rule's own size
    exposure = engine.planner.exposure("NVDA", engine.research.position(engine.store.watch("NVDA"), None))
    assert exposure["stop"] and exposure["standing"] == [] and exposure["risk"] == tight


async def test_the_account_is_put_under_stress_from_what_is_on_file_and_a_budget_leaves_room(engine: Engine):
    """The stress reads what the service already holds: positions, plans, working orders. A stock
    with a plan is measured to its stop, one without is assumed, and a budget for the whole account
    says what is left for the next plan - which the next analysis is then held to."""
    await a_plan_for(engine)
    result = engine.stress()
    by = {row["symbol"]: row for row in result["by_symbol"]}
    assert by["NVDA"]["planned"] and not by["NVDA"]["assumed_stop"]
    assert by["AAPL"]["assumed_stop"] and not by["AAPL"]["watched"]
    assert {gap["symbol"] for gap in result["missing"]} >= {"AAPL", "TSLA"}
    assert sum(part["amount"] for part in result["components"]) == pytest.approx(result["total"]["amount"])
    assert riskbook.room_pct(engine.planner, engine.research, engine.store, engine.settings, "NVDA") is None
    engine.settings.update({"tuning": {"stress_portfolio_budget_pct": 50.0}})
    room = riskbook.room_pct(engine.planner, engine.research, engine.store, engine.settings, "NVDA")
    others = engine.stress()
    assert room == pytest.approx(
        50.0 + (others["total"]["pct_of_equity"] - by["NVDA"]["total_pct"]), abs=0.05
    )
    # What could stand in for the stop right now, as the chain last listed it: quotes, and no model's price.
    snapshot = riskbook.put_snapshot(engine.research, "NVDA", stop=1.0)
    assert snapshot["stands_in"] and 0 < snapshot["bid"] <= snapshot["ask"] and snapshot["chain_at"]
    assert (
        riskbook.put_snapshot(engine.research, "AAPL", stop=1.0) is None
    )  # no chain read: nothing to record
    # No event with a date, and no calendar in a demonstration: nothing is estimated, and that is said.
    nothing = await engine.after_event("NVDA")
    assert nothing["available"] is False and nothing["why"]


async def test_the_morning_after_a_plans_event_is_estimated_for_the_holding_and_for_each_way(engine: Engine):
    """The holding as it is and the ways of being there at one budget, valued the morning after the
    next dated event the plan waits for; the budget is the reader's for one stock unless they name another."""
    later = (utcnow() + timedelta(days=3)).astimezone(MARKET_TZ)
    hearing = asking(f"{later:%Y-%m-%d %H:%M}", "听证会", "监管是否认定违规？", "减仓一半", "持有过听证")
    await a_plan_for(engine, [hearing])
    answer = await engine.after_event("NVDA", 2.0)
    assert answer["available"] and answer["event"]["from"] == "plan" and answer["event"]["what"] == "听证会"
    assert answer["event"]["horizon"] == (later.date() + timedelta(days=1)).isoformat()
    assert [case["key"] for case in answer["cases"]][:4] == ["up", "flat", "down", "dip"]
    assert answer["holding"]["shares"] == 40 and len(answer["holding"]["cases"]) == len(answer["cases"])
    assert answer["budget"]["pct"] == 2.0
    ways = {way["key"]: way for way in answer["comparison"]["ways"]}
    assert {"cash", "stock"} <= set(ways) and ways["stock"]["max_loss"] <= answer["budget"]["amount"]
    dollars = await engine.after_event("NVDA", budget_usd=1_000)
    assert dollars["budget"]["amount"] == dollars["comparison"]["budget"] == 1_000
    assert (await engine.after_event("NVDA"))["budget"]["pct"] == 5.0


def test_what_measures_risk_can_place_no_order():
    """The stress and the estimates read and are read: nothing that works them out can reach the desk
    or a broker's write, so no total and no comparison ever sends, changes or cancels an order."""
    package = Path(riskbook.__file__).resolve().parent
    for module in (
        "riskbook.py",
        "analytics/stress.py",
        "analytics/valuation.py",
        "analytics/alternatives.py",
    ):
        source = (package / module).read_text()
        for forbidden in (
            "submit_order",
            "submit_option_order",
            "replace_order",
            "cancel_order",
            "trading",
            "Desk",
        ):
            assert forbidden not in source, f"{module} must not be able to trade ({forbidden})"


def test_the_two_doors_read_and_estimate_and_ask_for_a_stock_that_is_watched(tmp_path):
    with TestClient(create_app(config(tmp_path))) as client:
        assert "stress" in client.get("/api/portfolio/stress").json()
        assert client.get("/api/stocks/NVDA/options/after-event").status_code == 404
        client.app.state.engine.store.add_watch("NVDA", "NVIDIA CORP", None)
        assert client.get("/api/stocks/NVDA/options/after-event?budget_pct=0").status_code == 400
        for query in ("budget_usd=0", "budget_usd=nan", "budget_usd=1&budget_pct=2", "budget_usd=1e30"):
            assert client.get(f"/api/stocks/NVDA/options/after-event?{query}").status_code == 400
        answer = client.get("/api/stocks/NVDA/options/after-event?budget_pct=2").json()
        assert answer["available"] in (True, False) and (answer["available"] or answer["why"])
