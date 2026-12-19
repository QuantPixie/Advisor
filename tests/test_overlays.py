"""Options as another way to carry out a plan: what is offered, what it costs, and when it is refused."""

from datetime import date, timedelta

import httpx

from advisor.analytics import overlays
from advisor.sources import Http
from advisor.sources.alpaca import Alpaca
from advisor.util import closed_for_the_day

TODAY = date(2026, 12, 1)
NEAR, MONTH = "2026-12-11", "2026-12-31"
SPOT = 160.0


def listed(kind: str, strike: float, bid: float, ask: float, expiry: str = NEAR, **more) -> dict:
    code = f"NVDA{date.fromisoformat(expiry):%y%m%d}{kind[0].upper()}{int(strike * 1000):08d}"
    return {"symbol": code, "kind": kind, "strike": strike, "expiry": expiry, "bid": bid, "ask": ask} | {
        "open_interest": 5000,
        **more,
    }


CHAIN = [
    listed("put", 150, 2.90, 3.10, delta=-0.22),  # the market's odds of ending under 150: about 22%
    listed("put", 155, 4.40, 4.60),
    listed("put", 140, 0.95, 1.05),
    listed("put", 115, 0.20, 0.30),
    listed("call", 170, 1.50, 1.70),
    listed("call", 180, 0.80, 0.90),
    listed("put", 150, 0.05, 0.10, expiry="2026-12-04"),  # gone before the event is over
    listed("call", 170, 4.00, 4.30, expiry=MONTH),
    listed("call", 150, 13.00, 13.40, expiry=MONTH),  # in the money: what stands in for the shares
    listed("call", 200, 0.90, 1.10, expiry=MONTH),
    listed("put", 135, 2.00, 2.20, expiry=MONTH),
    listed("put", 125, 0.90, 1.00, expiry=MONTH, open_interest=40),
    listed("put", 145, 0.00, 3.00, expiry=MONTH),  # nobody bids: it cannot be priced
]
SCENARIOS = [
    {"name": "乐观", "probability": 30, "price_low": 168, "price_high": 205},
    {"name": "基准", "probability": 45, "price_low": 135, "price_high": 172},
    {"name": "悲观", "probability": 25, "price_low": 110, "price_high": 138},
]
HELD = {"shares": 280.0, "cost_basis": 152.56}
ACCOUNT = {"equity": 26_000.0, "options_level": 3, "options_buying_power": 13_000.0}


def test_what_a_holding_risks_is_measured_against_the_readers_budget_and_puts_already_held_count():
    bare = overlays.risk(HELD, price=SPOT, stop=115.0, equity=26_000.0, budget_pct=5.0)
    assert (bare["weight_pct"], bare["loss_at_stop"], bare["loss_at_stop_pct"]) == (172.3, -12600.0, -48.5)
    assert bare["over_budget"]
    puts = [
        {"kind": "put", "strike": 150.0, "contracts": 2.0, "expiry": NEAR, "price": 3.0},
        {"kind": "call", "strike": 170.0, "contracts": -1.0, "expiry": NEAR, "market_value": -175.0},
    ]
    covered = overlays.risk(
        HELD, price=SPOT, stop=115.0, equity=26_000.0, budget_pct=5.0, options=puts, today=TODAY
    )
    assert covered["loss_at_stop"] == -12600.0 + 2 * 100 * 35 - 600 + 175
    small = overlays.risk({"shares": 5.0}, price=SPOT, stop=150.0, equity=26_000.0, budget_pct=5.0)
    assert not small["over_budget"] and small["loss_at_stop_pct"] == -0.2
    assert overlays.risk(HELD, price=SPOT, stop=None, equity=26_000.0, budget_pct=5.0)["over_budget"] is False
    assert overlays.risk(None, price=SPOT, stop=115.0, equity=26_000.0, budget_pct=5.0) is None


def test_current_portfolio_stress_deducts_marks_and_requires_a_common_expiry():
    args = dict(price=145.8, stop=104, equity=30_000, budget_pct=5, today=TODAY)
    put = {"kind": "put", "strike": 149, "contracts": 2, "expiry": NEAR, "price": 4}
    valued = overlays.risk({"shares": 240}, **args, options=[put])
    assert valued["loss_at_stop"] == -10032 + 9000 - 800
    assert valued["valuation_expiry"] == NEAR and valued["over_budget"]
    # Missing options during settlement must not turn the same portfolio into plain stock.
    pending = overlays.risk({"shares": 240}, **args, options=[], settling=True)
    assert pending["valuation_issue"] == "settlement" and pending["loss_at_stop"] is None
    for changes, why in [
        ({"price": None, "cost": 4}, "mark"),
        ({"expiry": MONTH}, "expiry"),
        ({"standard": False}, "terms"),
        ({"expiry": "2026-11-30"}, "expiry"),
    ]:
        unknown = overlays.risk({"shares": 240}, **args, options=[put, put | changes])
        assert unknown["valuation_issue"] == why and unknown["loss_at_stop"] is None
        assert unknown["loss_at_stop_pct"] is None and not unknown["over_budget"]


def test_puts_stand_in_for_a_stop_for_the_shares_they_reach_and_the_stop_is_for_the_rest_alone():
    """A stop and a put are two ways of doing one thing. A put the account holds stands in for the
    plan's stop while it lasts, for the hundred shares it is on: struck at or above the stop and not
    expired, they lose no more under it than they would at the stop. With every share under such a
    put the stop sleeps; with some under none, the stop is in effect for those and for no others -
    a share sold from under a put leaves a put and nothing it protects."""
    held = [{"kind": "put", "strike": 150.0, "contracts": 2.0, "expiry": NEAR}]
    assert overlays.stands_in(held, shares=200.0, stop=140.0, today=TODAY) == {
        "contracts": 2.0,
        "strike": 150.0,
        "shares": 200,
        "until": NEAR,
        "left_out": 0,
    }
    assert overlays.stands_in(held, shares=200.0, stop=150.0, today=TODAY)  # struck at the stop itself
    # Struck under the stop, the holding would lose more than the plan allows before the put pays.
    assert overlays.stands_in(held, shares=200.0, stop=155.0, today=TODAY) is None
    # Shares no put is under have nothing but the stop: it is for those eighty, and the two hundred
    # are the puts' to answer for.
    partly = overlays.stands_in(held, shares=280.0, stop=140.0, today=TODAY)
    assert (partly["contracts"], partly["shares"], partly["left_out"]) == (2.0, 200, 80)
    # By the lot, never for more shares than are held, and a fraction of a share is nobody's to sell.
    fewer = overlays.stands_in(held, shares=150.0, stop=140.0, today=TODAY)
    assert (fewer["shares"], fewer["left_out"]) == (150, 0)
    odd = overlays.stands_in(held, shares=250.7, stop=140.0, today=TODAY)
    assert (odd["shares"], odd["left_out"]) == (200, 50)
    assert overlays.stands_in(held, shares=200.7, stop=140.0, today=TODAY)["left_out"] == 0
    # They stand in through the day they expire, and not a day longer.
    assert overlays.stands_in(held, shares=200.0, stop=140.0, today=date.fromisoformat(NEAR))
    assert overlays.stands_in(held, shares=200.0, stop=140.0, today=date(2026, 12, 12)) is None
    # A put that was sold protects nothing, nor does a call; and a plan without a stop has no line to
    # stand in for.
    sold = [{"kind": "put", "strike": 150.0, "contracts": -2.0, "expiry": NEAR}]
    call = [{"kind": "call", "strike": 150.0, "contracts": 2.0, "expiry": NEAR}]
    assert overlays.stands_in(sold, shares=200.0, stop=140.0, today=TODAY) is None
    assert overlays.stands_in(call, shares=200.0, stop=140.0, today=TODAY) is None
    assert overlays.stands_in(held, shares=200.0, stop=None, today=TODAY) is None
    assert overlays.stands_in(held, shares=0.0, stop=140.0, today=TODAY) is None
    # Several of them: the cover is as low as the lowest strike and lasts as long as the first to expire.
    both = [*held[:1], {"kind": "put", "strike": 145.0, "contracts": 1.0, "expiry": MONTH}]
    both[0] = both[0] | {"contracts": 1.0}
    cover = overlays.stands_in(both, shares=200.0, stop=140.0, today=TODAY)
    assert (cover["contracts"], cover["strike"], cover["until"], cover["left_out"]) == (2.0, 145.0, NEAR, 0)
    # One of the two struck under the stop: the other answers for its hundred, the stop for the rest.
    one = overlays.stands_in(both, shares=200.0, stop=148.0, today=TODAY)
    assert (one["contracts"], one["strike"], one["shares"], one["left_out"]) == (1.0, 150.0, 100, 100)


def test_a_put_spread_stands_in_for_a_stop_only_down_to_the_strike_sold_under_it():
    """Invariant 20: a put with a lower put sold under it - a spread - pays nothing more once the
    price is at or under the strike sold, where the put sold takes back, dollar for dollar, what the
    put held pays. So it stands in for the stop only while the price is above that strike, and the
    cover says how far down it holds. The price asked about is the stop's own until the price is
    under it: protection is taken to be used up only where it was seen to be."""
    spread = [
        {"kind": "put", "strike": 150.0, "contracts": 2.0, "expiry": NEAR},
        {"kind": "put", "strike": 130.0, "contracts": -2.0, "expiry": NEAR},
    ]
    whole = {"contracts": 2.0, "strike": 150.0, "shares": 200, "until": NEAR, "left_out": 0}

    def cover(options: list[dict], price: float | None = None) -> dict | None:
        return overlays.stands_in(options, shares=200.0, stop=140.0, today=TODAY, price=price)

    def spent(options: list[dict], price: float | None = None) -> dict | None:
        return overlays.used_up(options, shares=200.0, stop=140.0, today=TODAY, price=price)

    # Above the strike sold the stop sleeps as under any put, and is told where that ends.
    for price in (None, 160.0, 140.0, 135.0, 130.01):
        assert cover(spread, price) == whole | {"down_to": 130.0, "below": 0} and spent(spread, price) is None
    # At or under it the spread answers for nothing: every share is the stop's again, and why is said.
    for price in (130.0, 120.0):
        assert cover(spread, price) is None and spent(spread, price) == {"contracts": 2.0, "down_to": 130.0}
    # Sold at or above the stop, it never stands in: the stop would act where it has stopped paying.
    # So does a put sold at the very strike of the one held, in another month: it takes back all of it.
    for sold in ({"strike": 140.0}, {"strike": 145.0}, {"strike": 150.0, "expiry": MONTH}):
        high = [spread[0], spread[1] | sold]
        assert cover(high) is None and cover(high, 160.0) is None
        assert spent(high) == {"contracts": 2.0, "down_to": sold["strike"]}
    # One plain put and one spread: under the strike sold the plain one still answers for its
    # hundred, and the stop is for the other hundred alone.
    mixed = [spread[0], spread[1] | {"contracts": -1.0}]
    assert cover(mixed) == whole | {"down_to": 130.0, "below": 100}
    assert cover(mixed, 125.0) == whole | {"contracts": 1.0, "shares": 100, "left_out": 100}
    assert spent(mixed, 125.0) == {"contracts": 1.0, "down_to": 130.0}
    # Two strikes sold: the cover gives way first at the higher, and then at the lower.
    stepped = [spread[0], *(spread[1] | {"strike": strike, "contracts": -1.0} for strike in (135.0, 125.0))]
    assert cover(stepped) == whole | {"down_to": 135.0, "below": 100}
    assert cover(stepped, 132.0) == whole | {"contracts": 1.0, "shares": 100, "left_out": 100} | {
        "down_to": 125.0,
        "below": 0,
    }
    assert cover(stepped, 125.0) is None
    # More puts than the shares need: a spread used up costs no share the others do not answer for,
    # and nothing is said of it.
    spare = [spread[0] | {"contracts": 3.0}, spread[1] | {"contracts": -1.0}]
    assert cover(spare) == whole | {"contracts": 3.0} and cover(spare, 120.0) == whole
    assert spent(spare, 120.0) is None
    # What the puts held pay is less what the puts sold under them take back.
    assert overlays.held_protection(spread, 120.0) == 100 * (2 * 30 - 2 * 10)
    assert overlays.held_protection(spread, 140.0) == 100 * 2 * 10
    # A put held bears one put sold under it: of two, the higher ends its protection, and what the
    # other loses is its own.
    two = [
        spread[0] | {"contracts": 1.0},
        *(spread[1] | {"strike": s, "contracts": -1.0} for s in (135.0, 125.0)),
    ]
    assert overlays.held_protection(two, 120.0) == 100 * (30 - 15)


def test_a_put_sold_under_a_put_held_is_a_spread_whatever_its_expiry_and_one_sold_above_it_is_not():
    """Invariant 20: which puts sold count as the other leg of a spread. One under a put held, while
    both are there, whether or not they expire together; the puts held below the stop bear those
    under them first; and one struck above every put held is no leg of a spread - what it loses is
    its own. On the evening of their last day, puts are the broker's work: one held counts whole,
    and one sold takes nothing back."""
    long = {"kind": "put", "strike": 150.0, "contracts": 1.0, "expiry": NEAR}
    short = {"kind": "put", "strike": 130.0, "contracts": -1.0, "expiry": NEAR}
    plain = {"contracts": 1.0, "strike": 150.0, "shares": 100, "until": NEAR, "left_out": 0}

    def cover(options: list[dict], price: float | None = None, **more) -> dict | None:
        return overlays.stands_in(options, shares=100.0, stop=140.0, price=price, **({"today": TODAY} | more))

    # Two expiries: the protection ends at the strike sold all the same, while both are there.
    assert cover([long, short | {"expiry": MONTH}]) == plain | {"down_to": 130.0, "below": 0}
    later = [long | {"expiry": MONTH}, short]
    assert cover(later) == plain | {"until": MONTH, "down_to": 130.0, "below": 0}
    assert cover(later, 120.0) is None
    assert cover(later, 120.0, today=date(2026, 12, 12)) == plain | {"until": MONTH}  # the put sold is gone
    # A put held under the stop stands in for nothing, and bears the sale under it first.
    low = {"kind": "put", "strike": 120.0, "contracts": 1.0, "expiry": NEAR}
    assert cover([long, low, short | {"strike": 110.0}]) == plain
    assert cover([long, low, short | {"strike": 110.0}], 100.0) == plain
    assert cover([long, low, short | {"strike": 125.0}]) == plain | {"down_to": 125.0, "below": 0}
    # Struck above every put held - a put sold at a tranche, say - it is no leg of a spread.
    assert cover([long, short | {"strike": 155.0}]) == plain
    assert cover([long, short | {"strike": 155.0}], 120.0) == plain
    assert overlays.held_protection([long, short | {"strike": 155.0}], 120.0) == 100 * 30
    # After the bell on their last day: the put held counts whole whatever was sold under it, and a
    # put sold that expires then takes nothing back from the one held.
    tonight = {"expiry": TODAY.isoformat()}
    last = [long | tonight, short | tonight]
    assert cover(last, 120.0) is None  # while the session is on, the spread is what it is
    assert cover(last, 120.0, closed=True) == plain | {"until": TODAY.isoformat()}
    assert cover([long | tonight, short | {"expiry": MONTH}], 120.0, closed=True) == plain | {
        "until": TODAY.isoformat()
    }
    assert cover([long | {"expiry": MONTH}, short | tonight], 120.0, closed=True) == plain | {"until": MONTH}


def test_puts_on_their_last_day_count_as_the_account_had_them_at_the_bell_until_the_day_is_out():
    """What becomes of puts on their last day is the broker's work of that evening, and while it is
    under way the account may show the shares without them. Once the bell has rung, the puts whose
    last day it is count for no fewer than the account had when it rang - gone from the listing,
    still there, or fewer by then - and a share they answered for is still not the stop's to sell."""
    last = {"kind": "put", "strike": 150.0, "contracts": 2.0, "expiry": TODAY.isoformat()}
    later = {"kind": "put", "strike": 150.0, "contracts": 1.0, "expiry": NEAR}
    call = {"kind": "call", "strike": 170.0, "contracts": -1.0, "expiry": TODAY.isoformat()}
    sold = {"kind": "put", "strike": 130.0, "contracts": -2.0, "expiry": TODAY.isoformat()}

    def counted(listed: list[dict], kept: list[dict] | None, closed: bool = True) -> dict[float, float]:
        """By strike, how many puts on their last day there are to go by."""
        return {
            row["strike"]: row["contracts"]
            for row in overlays.last_day_puts(
                overlays.at_the_bell(listed, kept, today=TODAY, closed=closed), TODAY
            )
        }

    # What is written down: the puts held that expire today, by strike, and nothing else of the listing.
    half = last | {"contracts": 1.0, "underlying": "NVDA", "contract": "X"}
    assert overlays.last_day_puts([half, later, call, sold, half], TODAY) == [last]
    assert overlays.last_day_puts([later, call, sold], TODAY) == []
    kept = [last]
    # While the session is on the listing is all there is: they can still be sold.
    assert overlays.at_the_bell([later], kept, today=TODAY, closed=False) == [later]
    assert counted([], kept, closed=False) == {}
    # After the bell those written down count, whatever the account lists of them by then: gone,
    # all still there, or one of the two already dealt with. Never twice, and never fewer.
    doubted = last | {"settling": True}  # marked: nothing has yet said what became of them
    assert overlays.at_the_bell([later], kept, today=TODAY, closed=True) == [later, doubted]
    assert overlays.at_the_bell([later, last], kept, today=TODAY, closed=True) == [later, doubted]
    assert (
        counted([], kept)
        == counted([last], kept)
        == counted([last | {"contracts": 1.0}], kept)
        == {150.0: 2.0}
    )
    # More of them in the listing than were written down, or at another strike: those count as well.
    assert counted([last | {"contracts": 3.0}], kept) == {150.0: 3.0}
    assert counted([last | {"strike": 145.0, "contracts": 1.0}], kept) == {145.0: 1.0, 150.0: 2.0}
    # Nothing was written down: what the account lists is all there is to go by.
    assert overlays.at_the_bell([last], None, today=TODAY, closed=True) == [last]
    assert overlays.at_the_bell([last], [], today=TODAY, closed=True) == [last]
    # What was written down on another day says nothing about this one.
    assert counted([], [last | {"expiry": NEAR}]) == {}
    # So on that evening, with the puts gone from the account, the stop is still for the rest alone.
    evening = overlays.at_the_bell([], kept, today=TODAY, closed=True)
    cover = overlays.stands_in(evening, shares=300.0, stop=140.0, today=TODAY)
    assert (cover["shares"], cover["left_out"], cover["until"]) == (200, 100, TODAY.isoformat())
    # An exercise that has already taken its shares leaves nothing for the stop to sell that evening.
    assert overlays.stands_in(evening, shares=100.0, stop=140.0, today=TODAY)["left_out"] == 0


def test_expired_puts_stay_in_doubt_until_the_brokers_record_and_the_shares_account_for_them():
    """Invariant 20: 240 shares, two puts at 149, a stop at 104. From the bell of the puts' last
    day they answer for their two hundred shares until something proves what became of them - the
    next day as well, and whatever their strike. Fewer shares alone prove nothing (another sale),
    and neither does a record of exercise while the shares are still there; the two together do,
    where no sale explains the shares, and then nothing is taken off twice.
    A record that they expired gives the shares back."""
    day, after = TODAY.isoformat(), TODAY + timedelta(days=1)
    kept = [{"kind": "put", "strike": 149.0, "expiry": day, "contracts": 2.0}]
    event = {"option": "put", "strike": 149.0, "expiry": day, "contracts": 2.0}

    def left(
        shares: float, listed: tuple = (), today=after, stop: float = 104.0, events: tuple = ()
    ) -> tuple:
        options = overlays.at_the_bell(list(listed), kept, today=today, closed=True, day=day, events=events)
        cover = overlays.stands_in(options, shares=shares, stop=stop, today=today, price=stop - 1)
        doubt = overlays.settling(options, shares)
        assert (cover or {}).get("settling") == doubt
        return (cover["left_out"] if cover else None), doubt and doubt["shares"]

    def gone(shares: float, said: list, sold: float | None = 0.0, counted: float | None = 240.0) -> list:
        record = {"day": day, "puts": kept, "shares": counted}
        return overlays.delivered(record, said, shares=shares, sold=sold)

    for today in (TODAY, after, after + timedelta(days=30)):  # midnight lets nothing go, nor a month
        assert left(240.0, today=today) == (40, 200)
    assert left(240.0, listed=kept) == (40, 200)  # still listed a day late
    # The shares are down by two hundred and nothing says why: it may be another sale. All in doubt.
    assert left(40.0) == (0, 40) and gone(40.0, []) == []
    # The broker says exercised, the shares still all there: owed, not yet gone.
    exercised = [event | {"kind": "exercised"}]
    assert gone(240.0, exercised) == [] and left(240.0, events=exercised) == (40, 200)
    # Both: delivered. The forty left are the stop's, and nothing is taken off them a second time.
    both = gone(40.0, exercised)
    assert both == [event | {"kind": "delivered"}] and left(40.0, events=exercised + both) == (None, None)
    one = [event | {"kind": "exercised", "contracts": 1.0}]
    assert left(140.0, events=one + gone(140.0, one)) == (40, 100)  # one of the two
    # Shares that went in a sale of the reader's own are not shares an exercise took.
    assert (
        gone(40.0, exercised, sold=200.0) == [] and gone(40.0, exercised, sold=100.0)[0]["contracts"] == 1.0
    )
    assert gone(140.0, exercised, sold=-100.0)[0]["contracts"] == 2.0  # bought a hundred meanwhile
    # Without the count at the bell, or the account's executions, nobody can say: in doubt.
    assert gone(40.0, exercised, counted=None) == [] and gone(40.0, exercised, sold=None) == []
    assert left(40.0, events=exercised) == (0, 40)
    # Expired, says the broker: they took nothing.
    assert left(240.0, events=[event | {"kind": "expired"}]) == (None, None)
    assert left(240.0, events=[event | {"kind": "expired", "contracts": 1.0}]) == (140, 100)
    # A record of other contracts says nothing of these.
    for other in ({"expiry": NEAR}, {"strike": 150.0}, {"option": "call"}):
        assert left(240.0, events=[event | {"kind": "expired"} | other]) == (40, 200)
        assert gone(40.0, [event | {"kind": "exercised"} | other]) == []
    # A put struck under the stop takes its shares when exercised like any other: not skipped.
    assert left(240.0, stop=160.0) == (40, 200)
    # Before the bell of their day the account alone speaks.
    early = overlays.at_the_bell([], kept, today=TODAY, closed=False, day=day)
    assert early == [] and overlays.settling(early, 240.0) is None


def test_a_later_lot_of_puts_is_kept_in_doubt_behind_an_earlier_one_and_tokens_name_what_was_shown():
    """One lot in doubt does not let the next go unwatched: with the first still unaccounted for,
    the puts that expired after it are in doubt from their own bell too. And the token the reader
    confirms by is of the account, the shares held and everything written down."""
    first, second = TODAY.isoformat(), (TODAY + timedelta(days=7)).isoformat()
    put = {"kind": "put", "strike": 149.0, "contracts": 1.0}
    record = {
        "day": first, "puts": [put | {"expiry": first}], "shares": 240.0, "account": "A", "events": [],
        "later": [{"day": second, "puts": [put | {"expiry": second}]}], "released": None,
    }  # fmt: skip
    terms = {"account": "A", "closed": True}
    week = date.fromisoformat(second)
    between = overlays.counted([put | {"expiry": second}], record, today=week - timedelta(days=1), **terms)
    assert overlays.settling(between, 240.0) == {"contracts": 1.0, "shares": 100, "day": first}
    both = overlays.counted([], record, today=week + timedelta(days=1), **terms)
    assert overlays.settling(both, 240.0) == {"contracts": 2.0, "shares": 200, "day": first}
    assert (
        overlays.stands_in(both, shares=240.0, stop=104.0, today=week + timedelta(days=1))["left_out"] == 40
    )
    # Another account's record, or one the reader has looked into, adds nothing.
    assert overlays.counted([], record, today=week, **terms | {"account": "B"}) == []
    assert overlays.counted([], record | {"released": "2026-12-09"}, today=week, **terms) == []

    token = overlays.settlement_token(record, account="A", shares=240)
    assert token and overlays.settlement_token(record, account=None, shares=240) is None
    changed = [
        overlays.settlement_token(record, account="B", shares=240),
        overlays.settlement_token(record, account="A", shares=40),
        overlays.settlement_token(record | {"later": []}, account="A", shares=240),
        overlays.settlement_token(record | {"events": [{"kind": "expired"}]}, account="A", shares=240),
        overlays.settlement_token(record | {"events": [{"kind": "exercised"}]}, account="A", shares=240),
        overlays.settlement_token(record | {"shares": None, "account": None}, account="A", shares=240),
    ]
    assert token not in changed and len(set(changed)) == len(changed)


def test_protection_outlives_the_event_covers_whole_lots_and_is_priced_against_the_reader():
    put, spread, collar = overlays.protection(
        CHAIN,
        today=TODAY,
        spot=SPOT,
        shares=280.0,
        stop=140.0,
        target=168.0,
        event_day=date(2026, 12, 3),
        level=3,
        buying_power=13_000.0,
    )
    assert (put["kind"], put["expiry"], put["contracts"], put["floor"]) == ("protective_put", NEAR, 2, 150.0)
    assert (put["shares"], put["left_out"], put["spans"]) == (200, 80.0, "2026-12-03")
    assert put["cash"] == -620.0 and put["legs"][0]["price"] == 3.10  # bought at the ask
    assert (
        "买入 2 张 2026-12-11 到期、行权价 150 的看跌期权" in put["ticket"] and "限价 3.10" in put["ticket"]
    )
    assert (spread["kind"], spread["protects_down_to"], spread["cash"]) == ("put_spread", 140.0, -430.0)
    assert [leg["price"] for leg in spread["legs"]] == [3.10, 0.95]  # and what is sold, at the bid
    assert (collar["kind"], collar["cap"], collar["cash"]) == ("collar", 180.0, -460.0)
    assert any("由持有的正股担保" in line for line in collar["cautions"])
    # Two legs are one order at what the two come to: sent apart, one could fill and leave the other.
    assert "限价" not in collar["ticket"]
    assert collar["ticket"].endswith("两腿作为一笔组合单一起成交，每股净付出不超过 2.30")
    assert all(play["eligible"] for play in (put, spread, collar))

    whole = overlays.compared(put, spot=SPOT, shares=280.0, scenarios=SCENARIOS, stop=115.0)
    by_label = {row["label"]: row for row in whole["outcomes"]}
    assert by_label["跌到止损位"]["plain"] == -12600.0
    assert by_label["跌到止损位"]["with"] == -12600.0 + 200 * 35 - 620  # the floor holds for two lots
    # It costs its premium when it was not needed. A scenario looks months ahead and the put expires
    # in days, so the scenarios' likelihoods are not carried over and nothing is averaged.
    assert by_label["乐观情景"]["with"] == by_label["乐观情景"]["plain"] - 620
    assert whole["weighed"] is None and all("probability" not in row for row in whole["outcomes"])

    # A leg sold for next to nothing is not worth what it gives up: with the stop far below, the put
    # sold there pays 0.20 against 3.10, so no spread is offered.
    asked = {"today": TODAY, "spot": SPOT, "target": 168.0}
    hearing = date(2026, 12, 3)
    far = overlays.protection(
        CHAIN, shares=280.0, stop=115.0, event_day=hearing, level=3, buying_power=13_000.0, **asked
    )
    assert [play["kind"] for play in far] == ["protective_put", "collar"]

    # Less than a lot cannot be protected; an account without the level, or the money, is told why.
    asked |= {"stop": 140.0}
    assert overlays.protection(CHAIN, shares=21.0, event_day=None, level=3, buying_power=1.0, **asked) == []
    month = overlays.protection(CHAIN, shares=280.0, event_day=None, level=2, buying_power=100.0, **asked)
    assert {play["expiry"] for play in month} == {MONTH}  # with no event to outlive: about a month out
    assert month[0]["floor"] == 135.0  # the nearest strike under it that somebody bids for
    narrow = overlays.protection(CHAIN, shares=280.0, event_day=hearing, level=2, buying_power=100.0, **asked)
    assert "需要约 620 美元" in narrow[0]["why_not"] and "需要 3 级" in narrow[1]["why_not"]
    unknown = overlays.protection(
        CHAIN, shares=280.0, event_day=hearing, level=None, buying_power=None, **asked
    )
    assert unknown[0]["eligible"] and any("先确认已经开通" in line for line in unknown[0]["cautions"])

    # How long protection lasts is the analyst's to choose among the expiries listed; otherwise the rule's.
    def lasting(expiry):
        plays = overlays.protection(
            CHAIN, shares=280.0, event_day=hearing, level=3, buying_power=None, expiry=expiry, **asked
        )
        return [(play["expiry"], play["chosen"], play["spans"]) for play in plays[:1]]

    assert lasting(MONTH) == [(MONTH, True, None)]
    for unlisted in (None, "2026-12-18", "2026-12-01", "下周五"):  # not listed, already here, not a day
        assert lasting(unlisted) == [(NEAR, False, "2026-12-03")]


def test_a_brokers_clock_says_when_a_days_session_is_over_and_only_it_knows_of_an_early_close():
    """Invariant 20: the puts held at the bell on their last day answer for their shares that
    evening, and on a day that closes early the bell is the broker's to ring: its clock says the
    session is not on and opens next on a later day. Before the open of the same day, with the
    session on, or with a clock that says nothing, the day's session is not taken to be over."""
    friday = date(2026, 11, 27)  # the day after Thanksgiving: the session ends at one
    assert closed_for_the_day({"open": False, "next_open": "2026-11-30T09:30:00-05:00"}, friday)
    assert closed_for_the_day({"open": False, "next_open": "2026-11-30T14:30:00Z"}, friday)
    assert not closed_for_the_day({"open": False, "next_open": "2026-11-27T09:30:00-05:00"}, friday)
    assert not closed_for_the_day({"open": True, "next_open": "2026-11-30T09:30:00-05:00"}, friday)
    # A clock that names no next opening, or none that can be read, rings no bell of its own.
    for silent in ({"open": False, "next_open": None}, {"open": False, "next_open": "soon"}, {}, None):
        assert not closed_for_the_day(silent, friday)
    # Late on the evening before, by a clock kept in another zone: the day is New York's.
    assert not closed_for_the_day({"open": False, "next_open": "2026-11-27T14:30:00+00:00"}, friday)
    assert closed_for_the_day({"open": False, "next_open": "2026-11-28T03:30:00+00:00"}, date(2026, 11, 26))


def test_a_call_sold_at_a_target_and_a_put_sold_at_a_tranche_stand_in_for_the_resting_orders():
    targets = [{"id": "t1", "price": 168.0, "shares": 56}, {"id": "t2", "price": 200.0, "shares": 84}]
    first, second = overlays.covered_calls(
        CHAIN, today=TODAY, spot=SPOT, shares=280.0, targets=targets, level=1
    )
    assert (first["key"], first["expiry"], first["sells_at"], first["cash"]) == (
        "t1:covered_call",
        MONTH,
        170.0,
        400.0,
    )
    # A contract is a hundred shares, and it ties them up until it expires.
    assert any("比这一步计划的 56 股多" in line for line in first["cautions"])
    assert any("要先把这张看涨期权买回来" in line for line in first["cautions"])
    assert (second["sells_at"], second["contracts"], first["eligible"]) == (200.0, 1, True)
    sold = overlays.compared(first, spot=SPOT, shares=280.0, scenarios=SCENARIOS, stop=115.0)
    # At 153.5 nothing is sold either way.
    flat = next(row for row in sold["outcomes"] if row["label"] == "基准情景")
    assert flat["with"] - flat["plain"] == 400.0  # the premium is the whole difference
    assert overlays.covered_calls(CHAIN, today=TODAY, spot=SPOT, shares=80.0, targets=targets, level=1) == []

    entries = [{"id": "b1", "price": 135.0, "shares": 100}, {"id": "b2", "price": 126.0, "shares": 30}]
    (waiting,) = overlays.cash_secured_puts(
        CHAIN, today=TODAY, spot=SPOT, entries=entries, level=1, buying_power=13_000.0
    )
    assert (waiting["key"], waiting["buys_at"], waiting["cash"]) == ("b1:cash_secured_put", 135.0, 200.0)
    # The cash to take the shares must be there, and a put sold cannot simply be withdrawn.
    assert "需要约 13,500 美元" in waiting["why_not"] and not waiting["eligible"]
    assert any("要买回来才算撤" in line for line in waiting["cautions"])
    bought = overlays.compared(waiting, spot=SPOT, shares=0.0, scenarios=SCENARIOS, stop=None)
    # At 124 both ways own the shares.
    low = next(row for row in bought["outcomes"] if row["label"] == "悲观情景")
    assert (low["plain"], low["with"]) == (-1100.0, -900.0)
    thin = overlays.cash_secured_puts(
        CHAIN,
        today=TODAY,
        spot=SPOT,
        entries=[{"id": "b1", "price": 126.0, "shares": 200}],
        level=1,
        buying_power=None,
    )
    assert thin[0]["buys_at"] == 125.0 and any("持仓量很少" in line for line in thin[0]["cautions"])


def test_everything_a_plan_allows_is_worked_out_together_and_the_model_is_shown_what_it_costs():
    plan = {
        "stop": {"id": "s1", "price": 140.0},
        "targets": [{"id": "t1", "price": 168.0, "shares": 140, "status": "waiting"}],
        "entries": [{"id": "b1", "price": 135.0, "shares": 100, "status": "done"}],
    }
    plays = overlays.overlays(
        CHAIN,
        today=TODAY,
        spot=SPOT,
        position=HELD,
        plan=plan,
        account=ACCOUNT,
        scenarios=SCENARIOS,
        event_day=date(2026, 12, 3),
    )
    assert [play["key"] for play in plays] == [
        "position:protective_put",
        "position:put_spread",
        "position:collar",
        "t1:covered_call",
    ]  # the tranche that is dealt with asks for nothing
    assert all(play["outcomes"] for play in plays)
    quoted = overlays.indicative(CHAIN, today=TODAY, spot=SPOT)
    # Protection at more than one distance: what it must outlive is for whoever writes the plan to say.
    assert quoted["protective_put"] == [  # each with what the market's own prices put on a fall under it
        {"expiry": NEAR, "days": 10, "strike": 150.0, "cost_pct_of_price": 1.94, "market_odds_pct": 22},
        {"expiry": MONTH, "days": 30, "strike": 135.0, "cost_pct_of_price": 1.38, "market_odds_pct": None},
    ]
    assert quoted["long_call"] == {  # 13.40 for a call 10 in the money: 3.40 of it is for time and the floor
        "expiry": MONTH,
        "days": 30,
        "strike": 150.0,
        "cost_pct_of_price": 8.38,
        "for_time_pct_of_price": 2.12,
        "breakeven": 163.4,  # the stock has to end above it for the call to have paid for itself
        "market_odds_pct": None,
    }
    assert (quoted["sold_expiry"], quoted["sold_days"]) == (MONTH, 30)
    assert quoted["covered_call"] == {"strike": 200.0, "premium_pct_of_price": 0.56, "market_odds_pct": None}
    assert overlays.indicative([], today=TODAY, spot=SPOT) is None
    # Every use is shown with the market's own odds where the chain has them: of a call bought ending
    # above its strike, of shares under a call sold being called away, of a put sold ending in a purchase.
    priced = [
        listed("call", 150, 13.00, 13.40, expiry=MONTH, delta=0.71),
        listed("call", 180, 0.90, 1.10, expiry=MONTH, delta=0.12),
        listed("put", 140, 2.00, 2.20, expiry=MONTH, delta=-0.18),
    ]
    odds = overlays.indicative(priced, today=TODAY, spot=SPOT)
    assert odds["long_call"]["market_odds_pct"] == 71
    assert odds["covered_call"] == {"strike": 180.0, "premium_pct_of_price": 0.56, "market_odds_pct": 12}
    assert odds["cash_secured_put"] == {"strike": 140.0, "premium_pct_of_price": 1.25, "market_odds_pct": 18}


HEARING = {
    "what": "参院听证",
    "day": date(2026, 12, 3),
    "outcomes": [
        {"key": "a", "label": "确认违规", "probability": 25, "price_low": 120.0, "price_high": 140.0},
        {"key": "b", "label": "没有结论", "probability": 45, "price_low": 150.0, "price_high": 166.0},
        {"key": "c", "label": "澄清", "probability": 30, "price_low": 168.0, "price_high": 184.0},
    ],
}


def test_protection_bought_for_an_event_is_weighed_by_that_events_own_outcomes():
    asked = {"today": TODAY, "spot": SPOT, "shares": 280.0, "stop": 115.0, "target": 168.0}
    asked |= {"event_day": HEARING["day"], "level": 3, "buying_power": 13_000.0}
    put = overlays.protection(CHAIN, **asked)[0]
    compare = {"spot": SPOT, "shares": 280.0, "scenarios": SCENARIOS, "stop": 115.0}

    # The put expires eight days after the hearing: what it is worth then is what the hearing made of
    # the price, so the hearing's outcomes are the rows and their likelihoods are used.
    weighed = overlays.compared(put, **compare, event=overlays.told_by([HEARING], put["expiry"]))
    rows = {row["label"]: row for row in weighed["outcomes"]}
    assert list(rows) == ["确认违规", "没有结论", "澄清", "跌到止损位"]
    assert (rows["确认违规"]["price"], rows["确认违规"]["probability"]) == (130.0, 25)
    assert (rows["确认违规"]["plain"], rows["确认违规"]["with"]) == (-8400.0, -8400.0 + 200 * 20 - 620)
    assert rows["跌到止损位"].get("probability") is None  # the stop is a price, not an outcome
    said = weighed["weighed"]
    assert (said["event"], said["day"]) == ("参院听证", "2026-12-03")
    # 25% of -8,400, 45% of -560, 30% of +4,480; and the same with the put's 620 paid and its 4,000 back.
    assert said["expected"] == {"plain": -1008.0, "with": -628.0}
    assert said["worst"] == {
        "plain": -8400.0,
        "with": -5020.0,
    }  # only event outcomes, never the separate stop stress
    # Gained on average for each dollar lost on average: 1,344 against 2,352, then 1,158 against 1,786.
    assert said["gain_per_loss"] == {"plain": 0.57, "with": 0.65}
    # The analyst's outcomes put the price under the put's strike one time in four; the market, about 22%.
    assert (said["analyst_odds_pct"], said["market_odds_pct"]) == (25, 22)

    # A range that straddles the strike is walked, not read at its middle: at 150 the put pays nothing,
    # but over 140 to 160 it pays 2.50 a share on average, and half of that range is under the floor.
    even = [HEARING["outcomes"][0] | {"probability": 50, "price_low": 140.0, "price_high": 160.0}]
    even += [HEARING["outcomes"][2] | {"probability": 50}]
    straddled = overlays.compared(put, **compare, event=HEARING | {"outcomes": even})
    wide = straddled["outcomes"][0]
    assert (wide["price"], wide["plain"], wide["with"]) == (150.0, -2800.0, -2800.0 + 200 * 2.5 - 620)
    assert straddled["weighed"]["analyst_odds_pct"] == 25

    # Nothing is averaged where the odds and the option do not share a horizon, or the odds are not all there.
    month = overlays.protection(CHAIN, **(asked | {"event_day": None}))[0]
    assert month["expiry"] == MONTH and overlays.told_by([HEARING], MONTH) is None  # four weeks after it
    assert overlays.told_by([HEARING | {"day": date(2026, 12, 14)}], NEAR) is None  # the event comes after
    unpriced = HEARING | {"outcomes": [HEARING["outcomes"][0], HEARING["outcomes"][1] | {"price_low": None}]}
    assert overlays.told_by([unpriced], NEAR) is None
    assert overlays.told_by([], NEAR) is None
    # Of two events before the expiry it is the later one: its outcome is the news the price last heard.
    earlier = HEARING | {"what": "初裁", "day": date(2026, 12, 2)}
    assert overlays.told_by([earlier, HEARING], NEAR)["what"] == "参院听证"

    # Only protection is weighed so: an order's stand-in is compared at the scenarios' prices as before.
    plan = {"stop": {"id": "s1", "price": 115.0}, "entries": []}
    plan |= {"targets": [{"id": "t1", "price": 168.0, "shares": 140, "status": "waiting"}]}
    plays = overlays.overlays(
        CHAIN,
        today=TODAY,
        spot=SPOT,
        position=HELD,
        plan=plan,
        account=ACCOUNT,
        scenarios=SCENARIOS,
        event_day=HEARING["day"],
        events=[HEARING],
    )
    by_key = {play["key"]: play for play in plays}
    assert by_key["position:protective_put"]["weighed"]["expected"]["with"] == -628.0
    assert by_key["t1:covered_call"]["weighed"] is None
    assert by_key["t1:covered_call"]["outcomes"][0]["label"] == "乐观情景"


def test_a_call_in_place_of_the_shares_is_for_a_tranche_whose_price_has_come_and_never_for_more_shares():
    entries = [
        {"id": "b1", "price": 161.0, "shares": 120, "status": "waiting"},  # the price is there: buy now
        {"id": "b2", "price": 140.0, "shares": 100, "status": "waiting"},  # still waited for
    ]
    asked = {"today": TODAY, "spot": SPOT, "entries": entries, "level": 2, "buying_power": 13_000.0}
    (call,) = overlays.long_calls(CHAIN, **asked)
    # The latest expiry listed, struck a little in the money, for the tranche's own lot and no more.
    assert (call["key"], call["expiry"], call["strike"], call["contracts"]) == (
        "b1:long_call",
        MONTH,
        150.0,
        1,
    )
    assert (call["shares"], call["cash"], call["breakeven"], call["for_time"]) == (100, -1340.0, 163.4, 340.0)
    assert call["eligible"] and "买入 1 张 2026-12-31 到期、行权价 150 的看涨期权" in call["ticket"]
    assert any("到期就没了" in line for line in call["cautions"])
    assert not overlays.long_calls(CHAIN, **(asked | {"level": 1}))[0]["eligible"]  # buying takes level 2
    small = [{"id": "b1", "price": 161.0, "shares": 30, "status": "waiting"}]
    assert overlays.long_calls(CHAIN, **(asked | {"entries": small})) == []  # under half a lot: no contract

    sized = overlays.compared(call, spot=SPOT, shares=0.0, scenarios=SCENARIOS, stop=115.0)
    rows = {row["label"]: row for row in sized["outcomes"]}
    # Up, the call gives what the shares give less what was paid for time; down, it stops at what it cost.
    assert (rows["乐观情景"]["plain"], rows["乐观情景"]["with"]) == (2650.0, 2650.0 - 340.0)
    assert (rows["跌到止损位"]["plain"], rows["跌到止损位"]["with"]) == (-4500.0, -1340.0)
    assert sized["weighed"] is None


def test_an_option_already_held_takes_its_lot_out_of_what_is_offered():
    plan = {"stop": {"id": "s1", "price": 140.0}, "entries": []}
    plan |= {"targets": [{"id": "t1", "price": 168.0, "shares": 140, "status": "waiting"}]}

    def offered(held: list[dict]) -> list[str]:
        plays = overlays.overlays(
            CHAIN,
            today=TODAY,
            spot=SPOT,
            position=HELD,
            plan=plan,
            account=ACCOUNT,
            scenarios=SCENARIOS,
            event_day=date(2026, 12, 3),
            held=held,
        )
        return [f"{play['key']} x{play['contracts']}" for play in plays]

    bare = [
        "position:protective_put x2",
        "position:put_spread x2",
        "position:collar x2",
        "t1:covered_call x1",
    ]
    assert offered([]) == bare
    one_put = [{"kind": "put", "strike": 150.0, "contracts": 1.0, "expiry": MONTH, "price": 2.0}]
    assert offered(one_put)[0] == "position:protective_put x1"  # one lot is protected already
    # ...and the put that is held pays on both sides of the comparison: it is the holding as it is.
    second = overlays.protection(
        CHAIN,
        today=TODAY,
        spot=SPOT,
        shares=280.0,
        stop=140.0,
        target=168.0,
        event_day=None,
        level=3,
        buying_power=13_000.0,
        held_puts=1,
    )[0]
    compare = {"spot": SPOT, "shares": 280.0, "scenarios": SCENARIOS, "stop": 115.0}
    alone = overlays.compared(second, **compare)["outcomes"][-1]
    beside = overlays.compared(second, **compare, held=one_put)["outcomes"][-1]
    assert (second["already_covered"], second["shares"], second["left_out"]) == (100, 100, 80)
    for changed, why in [({"expiry": NEAR}, "expiry"), ({"price": None, "cost": 2.0}, "mark")]:
        other = overlays.compared(second, **compare, held=[one_put[0] | changed], event=HEARING)
        assert other["valuation_issue"] == why and other["weighed"] is None
        row = other["outcomes"][-1]
        assert row["plain"] is row["with"] is None
        assert row["difference"] == alone["with"] - alone["plain"]
    assert (alone["plain"], beside["plain"]) == (-12600.0, -12600.0 + 100 * (35 - 2))
    assert (
        beside["with"] - beside["plain"] == alone["with"] - alone["plain"]
    )  # what this put adds is the same
    assert offered([one_put[0] | {"contracts": 2.0}]) == ["t1:covered_call x1"]
    # Shares under a call that was sold back no other: one lot left for a call, none for a two-lot collar.
    one_call = [{"kind": "call", "strike": 180.0, "contracts": -1.0}]
    assert offered(one_call) == ["position:protective_put x2", "position:put_spread x2", "t1:covered_call x1"]
    assert offered([{"kind": "call", "strike": 180.0, "contracts": -2.0}]) == bare[:2]


async def test_alpaca_reads_the_options_an_account_holds_and_what_it_may_do_with_options():
    terms_status = 500

    def respond(request):
        if request.url.path == "/v2/account":
            balances = {"cash": "-28435.13", "buying_power": "27606.11", "options_buying_power": "13803.05"}
            balances |= {"maintenance_margin": "13420.5", "multiplier": "2"}
            return httpx.Response(200, json={"id": "live-1", "options_trading_level": 2, **balances})
        if request.url.path == "/v2/positions":
            shares = {"symbol": "NVDA", "asset_class": "us_equity", "side": "long", "qty": "280"}
            shares |= {"avg_entry_price": "152.56", "current_price": "160", "market_value": "44800"}
            put = {"symbol": "NVDA261211P00150000", "asset_class": "us_option", "side": "long", "qty": "2"}
            put |= {
                "avg_entry_price": "3.1",
                "current_price": "2.8",
                "market_value": "560",
                "unrealized_pl": "-60",
            }
            call = {"symbol": "NVDA261231C00170000", "asset_class": "us_option", "side": "short", "qty": "-1"}
            return httpx.Response(200, json=[shares, put, call | {"avg_entry_price": "4.0"}])
        if request.url.path.endswith("/options/contracts"):
            return httpx.Response(terms_status, json={"message": "unavailable"})
        quote = {"t": "2026-12-01T16:00:00Z", "bp": 1.90, "ap": 2, "c": "A", "bs": 5, "as": 3}
        return httpx.Response(200, json={"snapshots": {"NVDA261231P00095000": {"latestQuote": quote}}})

    http = Http("test-agent", transport=httpx.MockTransport(respond))
    try:
        source = Alpaca(http, "AK1", "fake")
        account = await source.account()
        assert (account["cash"], account["options_level"], account["options_buying_power"]) == (
            -28435.13,
            2,
            13803.05,
        )
        assert (account["maintenance_margin"], account["margin_multiplier"]) == (13420.5, 2.0)
        (stock,) = await source.positions()
        assert stock["shares"] == 280.0
        put, call = source.held_options()
        assert (put["underlying"], put["kind"], put["strike"], put["expiry"], put["contracts"]) == (
            "NVDA",
            "put",
            150.0,
            "2026-12-11",
            2.0,
        )
        assert (call["kind"], call["contracts"], call["cost"]) == ("call", -1.0, 4.0)  # sold short
        try:  # a hiccup reading the contracts' terms is an error, not a chain without open interest
            await source.option_chain("NVDA", 100)
            raise AssertionError("a failed read of the terms passed for an empty answer")
        except Exception as error:
            assert type(error).__name__ == "SourceError"
        terms_status = 403  # a data-only key: the chain still serves, without terms
        (served,) = await source.option_chain("NVDA", 100)
        assert served["open_interest"] is None and served["bid"] == 1.90
    finally:
        await http.close()
