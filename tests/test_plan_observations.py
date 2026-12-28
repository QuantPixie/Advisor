"""Touches of publicly stated buy prices. Every plan, price and time here is made up."""

import copy
from datetime import datetime

import pytest

from advisor.util import MARKET_TZ
from public_research.plan_observations import REASONS, STATUSES, observe
from public_research.privacy import PARTIAL


def at(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=MARKET_TZ).timestamp())


OPEN, CLOSE = at("2031-03-04T09:30"), at("2031-03-04T16:00")
NEXT_OPEN, NEXT_CLOSE = at("2031-03-05T09:30"), at("2031-03-05T16:00")
QUIET = {
    day: 110 for day in ("2031-03-03", "2031-03-04", "2031-03-05", "2031-03-07", "2031-03-10", "2031-11-28")
}


def step(key, price, **more):
    return {"id": key, "price": price, "weight_pct": 50, "why": "虚构的支撑位", **more}


def stop(price, basis="touch", **more):
    return {"id": "s1", "price": price, "basis": basis, "why": "虚构的失效位", **more}


def plan(*entries, guard=None, **later):
    return {"entries": list(entries), "stop": guard, "later": later}


def tape(first=OPEN, last=CLOSE, interval=300, changes=None):
    """Flat at 110, with [open, high, low, close] replaced at the given times."""
    changes = changes or {}
    return [[t, *changes.get(t, [110, 111, 109, 110]), 1000] for t in range(first, last, interval)]


def dip(low, begin=110):
    return [begin, max(begin, 110), low, max(low, 105)]


def run(book, bars, start=OPEN, until=CLOSE, **more):
    options = {
        "written": start or OPEN,
        "source": {"feed": "sip", "adjustment": "raw", "asof": until},
        "splits": [],
        "closes": QUIET,
    } | more
    result = observe(book, bars, start, until, **options)
    for row in result["entries"]:
        assert row.keys() == {"id", "price", "first", "status", "reason", "at", "exact"}
        assert row["status"] in STATUSES
        assert row["reason"] is None or row["reason"] in REASONS
        assert (row["reason"] is not None) == (row["status"] == "unknown")
        assert (row["at"] is not None) == (row["exact"] is not None) == (row["status"] == "touched")
    return result


def said(*args, **more):
    return [(row["status"], row["reason"]) for row in run(*args, **more)["entries"]]


def test_each_tranche_is_judged_on_its_own_and_the_input_is_left_alone():
    book = plan(step("b1", 100), step("b2", 95), guard=stop(90))
    before = copy.deepcopy(book)
    t = OPEN + 600
    result = run(book, tape(changes={t: dip(100)}))
    assert result["window"] == [OPEN, CLOSE] and result["stop"] == "touch"
    first, second = result["entries"]
    assert first == {
        "id": "b1",
        "price": 100.0,
        "first": True,
        "status": "touched",
        "reason": None,
        "at": t,
        "exact": True,
    }
    assert (second["status"], second["first"]) == ("not_touched", False)
    assert book == before


def test_a_pruned_first_tranche_never_promotes_the_second():
    assert run(plan(step("b2", 95)), tape())["entries"][0]["first"] is False


def test_steps_that_hang_on_an_event_are_not_observed():
    book = plan(
        step("b1", 100, until=["e1.a"]),
        step("b2", 98),
        guard=stop(80),
        entries=[step("b3", 99, after=["e1.b"])],
        stops=[stop(98, after=["e1.b"])],
    )
    assert said(book, tape(changes={OPEN: dip(97)})) == [("conditional", None)] * 3


def test_no_entries_and_no_plan():
    assert run(plan(), tape())["entries"] == run(None, tape())["entries"] == []


@pytest.mark.parametrize(
    ("entry", "guard", "reason"),
    [
        (step("b1", None), None, "price_missing"),
        (step("b1", 100, why=""), None, "text_withheld"),
        (step("b1", 100, why="虚构理由" + PARTIAL), None, "text_withheld"),
        (step("b1", 100), stop(None), "stop_unclear"),
        (step("b1", 100), stop(90, basis=None), "stop_unclear"),
        (step("b1", 100), stop(100), "plan_unclear"),
    ],
)
def test_what_the_review_hid_or_left_unclear_is_unknown(entry, guard, reason):
    assert said(plan(entry, guard=guard), tape(changes={OPEN: dip(99)})) == [("unknown", reason)]


@pytest.mark.parametrize(
    ("more", "reason"),
    [
        ({"source": None}, "source_unverified"),
        ({"source": {"feed": "sip", "adjustment": "all", "asof": CLOSE}}, "source_unverified"),
        ({"source": {"feed": "iex", "adjustment": "raw", "asof": CLOSE}}, "source_unverified"),
        ({"source": {"feed": "sip", "adjustment": "raw", "asof": CLOSE - 1}}, "data_ends_early"),
        ({"splits": None}, "splits_unchecked"),
        ({"splits": ["soon"]}, "splits_unchecked"),
        ({"splits": ["2031-03-04"]}, "split"),
        ({"start": None}, "no_start"),
        ({"start": 0}, "no_start"),
        ({"until": OPEN}, "superseded"),
    ],
)
def test_missing_provenance_start_or_units_is_unknown(more, reason):
    assert said(plan(step("b1", 100)), tape(changes={OPEN: dip(99)}), **more) == [("unknown", reason)]


def test_starting_after_a_split_does_not_convert_a_price_written_before_it():
    book, bars = plan(step("b1", 100)), tape(changes={OPEN: dip(99)})
    written = at("2031-02-27T17:00")
    assert said(book, bars, written=written, splits=["2031-03-03"]) == [("unknown", "split")]
    assert said(book, bars, splits=["2031-03-03"]) == [("touched", None)]
    assert said(book, bars, splits=["2031-03-05"]) == [("touched", None)]


@pytest.mark.parametrize("fault", ["missing", "repeated", "impossible", "untraded"])
def test_a_hole_is_never_read_as_untouched(fault):
    bars, t = tape(), OPEN + 600
    where = next(i for i, row in enumerate(bars) if row[0] == t)
    if fault == "missing":
        del bars[where]
    elif fault == "repeated":
        bars.append(list(bars[where]))
    elif fault == "impossible":
        bars[where][3] = 120
    else:
        bars[where][5] = 0
    assert said(plan(step("b1", 100)), bars) == [("unknown", "missing_bars")]


def test_untouched_needs_every_official_close():
    book = plan(step("b1", 100))
    assert said(book, tape(), closes=None) == [("unknown", "missing_close")]
    assert said(book, tape(), closes={"2031-03-04": 100}) == [("unknown", "closing_print")]
    # A session still running at the end of the window has no close to ask for.
    assert said(book, tape(), until=CLOSE - 300, closes=None) == [("not_touched", None)]


def test_a_touch_after_a_hole_is_known_only_where_no_stop_could_have_spoken():
    t = OPEN + 1200
    bars = [row for row in tape(changes={t: dip(99)}) if row[0] != OPEN]
    row = run(plan(step("b1", 100)), bars)["entries"][0]
    assert (row["status"], row["at"], row["exact"]) == ("touched", t, False)
    assert said(plan(step("b1", 100), guard=stop(90)), bars) == [("unknown", "stop_order_unclear")]


def test_a_hole_after_the_touch_changes_nothing():
    bars = [row for row in tape(changes={OPEN: dip(99)}) if row[0] != OPEN + 600]
    assert said(plan(step("b1", 100), guard=stop(90)), bars) == [("touched", None)]


@pytest.mark.parametrize("bars", [None, "bars", [[]], [["2031-03-04", 1, 1, 1, 1]], tape(OPEN + 60)])
def test_daily_malformed_or_shifted_bars_are_refused(bars):
    assert said(plan(step("b1", 100)), bars) == [("unknown", "invalid_bars")]


def test_partial_intervals_prove_no_touch():
    book = plan(step("b1", 100))
    start, until = OPEN + 60, CLOSE - 60
    assert said(book, tape(), start, until) == [("not_touched", None)]
    for t in (OPEN, CLOSE - 300):
        assert said(book, tape(changes={t: dip(99)}), start, until) == [("unknown", "boundary")]
    row = run(book, tape(changes={OPEN: dip(99), OPEN + 300: dip(98)}), start, until)["entries"][0]
    assert (row["status"], row["at"], row["exact"]) == ("touched", OPEN + 300, False)


def test_a_window_without_a_complete_regular_interval_is_unknown():
    book = plan(step("b1", 100))
    assert said(book, tape(), OPEN + 60, OPEN + 240) == [("unknown", "no_complete_interval")]
    saturday = at("2031-03-08T10:00")
    assert said(book, [], saturday, saturday + 3600) == [("unknown", "no_complete_interval")]


def test_a_touch_or_a_stop_before_the_start_comes_first():
    book = plan(step("b1", 100), step("b2", 95), guard=stop(90))
    start = OPEN + 1800
    bars = tape(changes={OPEN + 300: dip(99), start + 300: dip(94)})
    assert said(book, bars, start, written=OPEN) == [("touched_before", None), ("touched", None)]
    bars = tape(changes={OPEN + 300: [89, 110, 88, 105], start + 300: dip(94)})
    assert said(book, bars, start, written=OPEN) == [("withdrawn", None)] * 2


def test_the_order_of_a_buy_and_its_stop_inside_one_interval():
    book = plan(step("b1", 100), guard=stop(90))
    t = OPEN + 600
    for begin, expected in (
        (110, ("unknown", "stop_order_unclear")),
        (99, ("touched", None)),
        (89, ("withdrawn", None)),
    ):
        assert said(book, tape(changes={t: dip(88, begin)})) == [expected]


def test_a_stop_an_event_can_change_only_raises_doubt():
    t = OPEN + 600
    for book in (
        plan(step("b1", 100), guard=stop(90, until=["e1.a"])),
        plan(step("b1", 100), guard=stop(85), stops=[stop(90, after=["e1.a"])]),
    ):
        assert run(book, tape())["stop"] == "changeable"
        assert said(book, tape(changes={t: dip(88, 89)})) == [("unknown", "stop_order_unclear")]


def test_a_closing_stop_goes_by_the_official_close():
    book = plan(step("b1", 100), guard=stop(90, "close"))
    bars = tape() + tape(NEXT_OPEN, NEXT_CLOSE, changes={NEXT_OPEN: dip(99)})

    def outcome(**closes):
        return said(book, bars, until=NEXT_CLOSE, closes=closes)

    assert outcome() == [("unknown", "stop_order_unclear")]
    assert outcome(**{"2031-03-04": 110}) == [("touched", None)]
    assert outcome(**{"2031-03-04": 89}) == [("unknown", "closing_print")]
    # During the session such a stop does not speak.
    assert said(book, tape(changes={OPEN: dip(88)})) == [("touched", None)]


def test_extended_hours_prints_do_not_count():
    bars = [[OPEN - 300, *dip(90), 10], *tape(), [CLOSE, *dip(90), 10]]
    assert said(plan(step("b1", 100)), bars, OPEN - 600, CLOSE + 600) == [("not_touched", None)]


@pytest.mark.parametrize("interval", [60, 300])
def test_a_holiday_a_short_day_and_the_change_of_clocks(interval):
    book = plan(step("b1", 100))
    # Thanksgiving has no session, and the Friday after it ends at one o'clock.
    first, last = at("2031-11-28T09:30"), at("2031-11-28T13:00")
    bars = tape(first, last, interval)
    start, until = at("2031-11-27T09:30"), at("2031-11-28T17:00")
    assert said(book, bars, start, until, interval=interval) == [("not_touched", None)]
    # Daylight saving begins on 9 March 2031, between these two sessions.
    friday, monday = at("2031-03-07T09:30"), at("2031-03-10T09:30")
    assert monday - friday == 3 * 86400 - 3600
    bars = tape(friday, friday + 23400, interval) + tape(monday, monday + 23400, interval)
    assert said(book, bars, friday, monday + 23400, interval=interval) == [("not_touched", None)]


@pytest.mark.parametrize(
    "more", [{"interval": 86400}, {"written": OPEN + 1}, {"written": 0}, {"start": True}, {"until": 1.5}]
)
def test_impossible_arguments_are_errors(more):
    options = {"start": OPEN, "until": CLOSE, "written": OPEN} | more
    with pytest.raises(ValueError, match="invalid"):
        observe(plan(), [], options.pop("start"), options.pop("until"), **options)


@pytest.mark.parametrize("ids", [("b1", "b1"), ("b0",), ("买入",), (None,)])
def test_unrecognised_step_ids_are_errors(ids):
    with pytest.raises(ValueError, match="invalid plan steps"):
        run(plan(*(step(key, 100) for key in ids)), tape())
