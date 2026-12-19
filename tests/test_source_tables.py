"""Both editions of the public capability tables should reflect the selectable adapters."""

import json
from pathlib import Path

import pytest

from advisor import connections as c

BROKERS = (
    c.Alpaca,
    c.Moomoo,
    c.Tradier,
    c.Public,
    c.Tastytrade,
    c.Webull,
    c.RobinhoodBroker,
    c.SchwabBroker,
    c.TradeStationBroker,
)
LABELS = {"webull": "Webull US", "rtpr": "RTPR Wire", "massive": "Massive (Polygon.io)"}
WEBSITE = Path(__file__).parents[1] / "website" / "scripts"
BROKER_ACTIONS = ("held_options", "submit_option_order", "replace_order", "fills", "order_events", "history")


@pytest.mark.parametrize("guide", ["sources.md", "zh/sources.md"])
def test_documented_sources_follow_registry_and_broker_methods(guide):
    doc = (Path(__file__).parents[1] / "docs" / guide).read_text()
    sources, brokers = {}, {}
    for row in doc.splitlines():
        if not row.startswith("| ["):
            continue
        cells = row.strip("| ").split(" | ")
        label, link = cells[0][1:].split("](")
        assert link.startswith("https://") and link.endswith(")")
        assert len(cells) in {8, 9}
        table = sources if len(cells) == 8 else brokers
        assert label not in table
        table[label] = [cell != "—" for cell in cells[1:-1]]
        if table is sources:
            extras = cells[-1].lower()
            table[label].extend(
                any(word in extras for word in labels)
                for labels in (("earnings", "财报"), ("movers", "涨跌"), ("clock", "时钟"))
            )

    roles = (
        "market",
        "history",
        "intraday",
        "chart_stream",
        "news",
        "options",
        "calendar",
        "movers",
        "clock",
    )
    assert sources == {
        LABELS.get(name, provider.label): [provider.supports(task) for task in roles]
        for name, provider in c.PROVIDERS.items()
    }
    assert {cls.name for cls in BROKERS} == {key for key, p in c.PROVIDERS.items() if p.broker}
    assert len(brokers) == len(BROKERS)
    for cls in BROKERS:
        provider = c.PROVIDERS[cls.name]
        assert provider.supports("order_stream") == hasattr(cls, "order_events")
        assert brokers[LABELS.get(cls.name, provider.label)] == [
            True,
            *(hasattr(cls, action) for action in BROKER_ACTIONS),
        ]


@pytest.mark.skipif(not WEBSITE.parent.exists(), reason="The Python source distribution omits the website")
@pytest.mark.parametrize("lang", ["en", "zh"])
def test_website_features_match_each_provider(lang):
    """Matching totals can hide two providers swapped in both translations."""
    page = json.loads((WEBSITE / f"sources.{lang}.json").read_text())

    def coverage(section):
        table = page[section]
        rows = {name: [cell != "—" for cell in cells] for name, *cells in table["rows"]}
        assert len(rows) == len(table["rows"])
        assert rows.keys() == table["docs"].keys()
        return rows

    roles = (
        "market",
        "history",
        "intraday",
        "chart_stream",
        "news",
        "calendar",
        "options",
        "movers",
        "clock",
    )
    expected = {}
    for name, provider in c.PROVIDERS.items():
        features = [provider.supports(role) for role in roles]
        if any(features):
            # These two can qualify for stock checks. The live entitlement is checked at runtime.
            expected[LABELS.get(name, provider.label)] = [*features, name in {"alpaca", "tradier"}]
    for label in ("Google 新闻" if lang == "zh" else "Google News", "SEC EDGAR"):
        expected[label] = [role == "news" for role in (*roles, "checks")]
    assert coverage("data") == expected

    # The final column describes order restrictions. TradeStation accepts regular hours only.
    assert coverage("accounts") == {
        LABELS.get(cls.name, c.PROVIDERS[cls.name].label): [
            True,
            *(hasattr(cls, action) for action in BROKER_ACTIONS),
            cls is not c.TradeStationBroker,
            hasattr(cls, "night_session"),
            True,
        ]
        for cls in BROKERS
    }
