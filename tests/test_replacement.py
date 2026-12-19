from datetime import UTC, datetime

import pytest

from advisor.analytics.replacement import compare


def test_replacing_one_lot_has_a_different_exposure_from_adding_one_call():
    now = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
    leg = {
        "symbol": "NVDA290119C00090000",
        "kind": "call",
        "expiry": "2029-01-19",
        "strike": 90,
        "bid": 60.10,
        "ask": 61.25,
        "delta": 0.84,
        "iv": 0.52,
        "plan_quote": {
            "underlying": "NVDA",
            "standard": True,
            "quote_at": now.isoformat(),
            "quote_feed": "opra",
        },
    }
    result = compare(
        [
            leg,
            leg | {"symbol": "Adjusted", "plan_quote": {"standard": False}},
            leg | {"symbol": "Stale", "plan_quote": leg["plan_quote"] | {"quote_at": "2025-12-08"}},
            leg | {"kind": "put"},
        ],
        symbol="NVDA",
        spot=130.1,
        now=now,
        account={"equity": 50_000, "options_level": 2, "options_buying_power": 8_000},
        shares=140,
        max_order_pct=10,
    )
    assert result["calls_read"] == 3 and result["qualified"] == 1
    (c,) = result["candidates"]
    assert c["premium_max_loss"] == 6125 and c["time_value"] == 2115
    assert c["expiry_breakeven"] == 151.25 and c["exercise_cash"] == 9000
    assert c["account_checks"] == {"premium_funded": True, "level": True, "within_order_cap": False}
    assert c["shares_plus_call_pct_equity"] == pytest.approx(58.28, abs=0.01)
    assert c["after_replacing_100_pct_equity"] == pytest.approx(32.26, abs=0.01)
    assert [r["call_pl"] for r in c["expiry_cases"][:3]] == [-6125, -6125, -2115]
    assert result["excluded"] == {"unverified_terms": 1, "old_quote": 1}


def test_preference_cannot_count_shares_twice_or_elevate_an_unverified_contract():
    from advisor.analytics.replacement import review

    now = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)
    stamp = now.isoformat()
    c = {
        "quote_at": stamp,
        "feed": "opra",
        "after_replacing_100_pct_equity": 9,
        "shares_plus_call_pct_equity": 22,
        "premium_pct_equity": 3,
        "account_checks": {"level": True, "premium_funded": True, "within_order_cap": True},
    }
    args = dict(
        candidate=c,
        basis="existing_shares",
        whole_tranche=False,
        stance="hold",
        spot=100,
        quote={"price": 100, "as_of": stamp},
        now=now,
        free_shares=100,
        has_options=False,
        settling=False,
        options_known=True,
        accounts_current=True,
        account_as_of=stamp,
        orders_clear=True,
        complete=True,
        live=True,
        cap_pct=15,
        budget_pct=5,
    )
    assert review("CALL", **args)["preferred"] == "CALL"
    assert review("CALL", **(args | {"free_shares": 40}))["limitations"] == ["lot_or_stance"]
    assert review("CALL", **(args | {"basis": "new_tranche", "whole_tranche": True, "stance": "buy"}))[
        "limitations"
    ] == ["exposure"]
    assert review("CALL", **(args | {"complete": False}))["preferred"] is None
    assert review("FAKE", **(args | {"candidate": None}))["limitations"] == ["unknown_contract"]
