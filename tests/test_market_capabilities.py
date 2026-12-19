"""What a market source cannot do it does not have; prices that cannot check an order never set one off."""

from __future__ import annotations

import pytest
import test_service
from test_service import BUY, TWO_PUTS, OptionBroker, a_live_plan, trading_desk

from advisor.connections import PROVIDERS, news_poll_defaults, polled_news
from advisor.engine import FEED_POLLS, POLLED_NEWS
from advisor.settings import DEFAULTS
from advisor.sources import SourceError, execution_options, execution_quotes
from advisor.trading import TradingRefused

engine_fixture = test_service.engine


class Unsuitable:
    """A source that says its prices may not stand for an order's."""

    execution_quotes = False


def test_new_sources_need_explicit_stock_and_contract_entitlements_to_check_orders():
    assert not any(execution_quotes(item) for item in (object(), Unsuitable(), None))

    class Unverified:
        execution_quotes = "false"

        async def option_quotes(self, contracts):
            return {}

    quotes = Unverified()
    assert not execution_quotes(quotes) and not execution_options(quotes)
    quotes.execution_quotes = True
    assert execution_quotes(quotes) and not execution_options(quotes)
    quotes.execution_options = True
    assert execution_options(quotes)
    quotes.execution_quotes = False
    assert not execution_options(quotes)


async def test_rule_prices_that_cannot_check_an_order_never_set_one_off(engine_fixture, monkeypatch):
    engine = engine_fixture
    broker, desk, watch, advisory = await a_live_plan(engine)
    engine.settings.update({"trading": {"standing": True}})
    terms = dict(step_id="s1", branch="due") | engine.planner.standing_terms("NVDA", "s1", "due")
    sale = {"side": "sell", "type": "market", "sell_pct": 100, "time_in_force": "day"}
    authorised = desk.authorise(watch, (await desk.prepare_standing(watch, sale, **terms))["confirmation"])[0]

    monkeypatch.setattr(engine.research.market, "execution_quotes", False, raising=False)
    # No new order may be confirmed in advance on such prices ...
    with pytest.raises(ValueError, match="不能用来触发订单"):
        engine.planner.standing_terms("NVDA", "s1", "due")
    # ... one confirmed before the source changed is not sent on them ...
    outcome = await desk.fire("NVDA", advisory["id"], "s1", "due")
    assert outcome and not outcome["fired"] and "不能用来触发订单" in outcome["reason"]
    assert engine.store.standing_order(authorised["id"])["status"] == "failed" and not broker.sent
    # ... and an order the reader confirms now is not checked against them: the reader is told so.
    shown = await desk.prepare(watch, BUY)
    assert any("不能用来核对订单" in caution for caution in shown["cautions"])


class NoOptions:
    """A market source that lists no options: it has no option_chain at all."""

    name, label, feeds = "plain", "Plain", {"stocks": "Plain", "options": ""}


async def test_a_source_without_options_has_no_chain_and_says_so(engine_fixture):
    engine = engine_fixture
    engine.research.use(NoOptions())
    assert await engine.research.options_view("NVDA", 100.0, None, fresh=True) is None
    with pytest.raises(SourceError, match="不提供期权链"):
        await engine.research.contracts("NVDA", 100.0, expiries=(None, None), strikes=(90.0, 110.0))


def test_every_polled_news_source_has_a_job_and_an_interval_of_its_own():
    assert polled_news()["moomoo"] == 90
    assert set(FEED_POLLS) == {f"{name}_news" for name in polled_news()} and set(FEED_POLLS) <= set(
        POLLED_NEWS
    )
    assert news_poll_defaults().items() <= DEFAULTS["sources"].items()
    assert all(PROVIDERS[name].market for name in polled_news())


async def test_reference_only_option_quotes_cannot_check_an_order(engine_fixture, monkeypatch):
    engine = engine_fixture
    broker = OptionBroker()
    desk, _, watch = await trading_desk(engine, broker)
    engine.settings.update({"trading": {"options": True}})
    shown = await desk.prepare_option(watch, TWO_PUTS)
    snapshot = await desk._account_now("NVDA")

    monkeypatch.setattr(engine.research.market, "execution_quotes", False, raising=False)
    assert desk.state()["enabled"] and not desk.state()["options"]
    with pytest.raises(TradingRefused, match="核对期权委托"):
        await desk.prepare_option(watch, TWO_PUTS)
    with pytest.raises(TradingRefused, match="核对期权委托"):
        await desk.submit_option(watch, shown["confirmation"])
    with pytest.raises(TradingRefused, match="核对期权委托"):
        await desk._options_now("NVDA", TWO_PUTS, snapshot)
    assert not broker.option_sent
