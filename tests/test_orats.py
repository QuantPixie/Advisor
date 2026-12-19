"""ORATS options are a supplemental research feed, never an equity or execution feed."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest
import test_service

from advisor.sources import Http, SourceError, execution_quotes
from advisor.sources import orats as wire
from advisor.sources.orats import Orats

engine_fixture = test_service.engine
TODAY = date(2026, 12, 11)
EXPIRY = TODAY + timedelta(days=28)
CALL = "SPY270108C00100000"
ROW = {
    "ticker": "SPY",
    "tradeDate": "2026-12-11",
    "expirDate": EXPIRY.isoformat(),
    "strike": 100,
    "stockPrice": 9999,
    "callBidPrice": 2,
    "callAskPrice": 2.10,
    "callValue": 2.05,
    "putBidPrice": 0,
    "putAskPrice": 1.25,
    "putValue": 1.20,
    "putOpenInterest": 210,
    "callVolume": 0,
    "callBidSize": 30,
    "putAskSize": 12,
    "smvVol": 0.22,
    "delta": 0.62,
    "gamma": 0.02,
    "theta": -0.01,
    "vega": 0.06,
    "quoteDate": "2026-12-11T18:15:00Z",
    "updatedAt": "2026-12-11T18:15:09Z",
}


@pytest.mark.asyncio
async def test_delayed_orats_pairs_research_strikes_without_manufacturing_executable_ids(monkeypatch):
    monkeypatch.setattr(wire, "market_day", lambda: TODAY)
    paths = []

    def stand(request):
        assert request.url.host == "api.orats.io"
        assert request.url.params["ticker"] == "SPY"
        paths.append(request.url.path)
        return httpx.Response(200, json={"data": [ROW, ROW | {"strike": 130, "quoteDate": None}]})

    http = Http("tests", httpx.MockTransport(stand))
    try:
        source = Orats(http, "fake")
        await source.check()
        near = await source.option_chain("SPY", 100)
        broad = await source.analysis_chain("SPY", 100)
        assert paths == ["/datav2/strikes"]
        assert len(near) == 2 and len(broad["contracts"]) == 4
        assert not broad["complete"] and set(broad["issues"]) == {
            "terms_unavailable",
            "indicative_quotes",
            "open_interest_partial",
        }
        assert all(row["symbol"].startswith("ORATS:SPY:") and row["last"] is None for row in near)
        assert near[0]["delta"] == 0.62 and near[1]["delta"] == pytest.approx(-0.38)
        assert near[0]["quote_at"] == "2026-12-11T18:15:00Z"
        assert near[1]["bid"] is None and near[1]["open_interest"] == 210
        assert not execution_quotes(source) and not hasattr(source, "quotes") and not hasattr(source, "bars")
    finally:
        await http.close()


@pytest.mark.asyncio
async def test_live_orats_research_quote_only_accepts_matching_occ_and_redacts_quota_error():
    seen = []

    def stand(request):
        assert request.url.path == "/datav2/live/strikes/options"
        assert request.url.params["tickers"] == CALL
        seen.append(request.url.path)
        if len(seen) > 1:
            return httpx.Response(429, text="private-fake")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"optionSymbol": CALL, "bidPrice": 2, "askPrice": 2.1, "quoteDate": ROW["quoteDate"]},
                    {"optionSymbol": CALL[:-1] + "1", "bidPrice": 100},
                    {"ticker": "SPY", "stockPrice": 9999, "bid": 9999},
                ]
            },
        )

    http = Http("tests", httpx.MockTransport(stand))
    try:
        source = Orats(http, "private-fake", "Live")
        request = ["ORATS:SPY:2027-01-08:100.0:call:", CALL]
        assert await source.option_quotes(request) == {
            CALL: {"ask": 2.1, "bid": 2, "as_of": ROW["quoteDate"]},
        }
        with pytest.raises(SourceError) as error:
            await source.option_quotes([CALL])
        assert error.value.status == 429 and "private-fake" not in str(error.value)
    finally:
        await http.close()


async def test_configured_orats_does_not_replace_the_stock_source_or_run_without_choosing_it(
    engine_fixture,
    monkeypatch,
):
    engine = engine_fixture
    assert engine.settings["sources"]["options"] == ""
    source_patch = {"alpaca_key_id": "AK-fake", "alpaca_secret_key": "fake", "orats_api_token": "fake"}
    engine.apply_settings({"sources": source_patch})
    market = engine.research.market
    assert market.name == "alpaca" and engine.research.options_provider is market
    normal_calls, orats_calls = [], []

    async def chain(symbol, spot, **kwargs):
        normal_calls.append(symbol)
        return []

    monkeypatch.setattr(market, "option_chain", chain)
    date_range = (TODAY, EXPIRY)
    strikes = (90.0, 110.0)
    await engine.research.contracts("SPY", 100, expiries=date_range, strikes=strikes)
    assert normal_calls == ["SPY"]

    engine.apply_settings({"sources": {"options": "orats"}})
    supplemental = engine.research.options_provider
    assert supplemental.name == "orats" and engine.research.market is market

    async def supplemental_chain(symbol, spot, **kwargs):
        orats_calls.append((symbol, spot))
        return Orats._read_chain(supplemental, [ROW], symbol)["contracts"]

    monkeypatch.setattr(wire, "market_day", lambda: TODAY)
    monkeypatch.setattr(supplemental, "option_chain", supplemental_chain)
    read = await engine.research.contracts("SPY", 100, expiries=date_range, strikes=strikes)
    assert read["contracts"][0]["symbol"].startswith("ORATS:SPY:")
    await engine.research.options_view("SPY", 100, None, fresh=True)
    assert len(orats_calls) == 2 and normal_calls == ["SPY"]
    assert engine.research.chain("SPY")["research_only"] and engine.store.options_history("SPY") == []

    engine.apply_settings({"sources": {"options": ""}})
    assert engine.research.chain("SPY") is None and engine.research.options_provider is market
    await engine.research.contracts("SPY", 100, expiries=date_range, strikes=strikes)
    assert normal_calls == ["SPY", "SPY"]
    engine.apply_settings({"sources": {"options": "orats", "alpaca_key_id": "", "alpaca_secret_key": ""}})
    assert (
        engine.research.data_mode == "simulated"
        and engine.research.options_provider is engine.research.market
    )


async def test_separate_option_research_keeps_the_original_execution_book(engine_fixture, monkeypatch):
    engine = engine_fixture
    broker = test_service.OptionBroker()
    desk, _, watch = await test_service.trading_desk(engine, broker)
    engine.settings.update({"trading": {"options": True}})
    market = engine.research.market
    supplemental = Orats(engine.http, "fake", "Live")

    async def no_research_price(*args):
        raise AssertionError("an order asked ORATS for a price")

    monkeypatch.setattr(supplemental, "option_quotes", no_research_price)
    engine.research.use_options(supplemental)
    assert market is engine.research.market
    assert (await desk.prepare_option(watch, test_service.TWO_PUTS))["confirmation"]
