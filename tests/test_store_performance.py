"""Results that must survive early exits in the news and overview queries."""

from conftest import article

from advisor.analytics.market import market_metrics


def test_news_page_ranks_and_counts_matching_copies_before_pagination(store):
    def publish(day, **fields):
        at = f"2026-02-{day:02}T12:00:00Z"
        return store.add_news(article(str(day), "Release", published_at=at, **fields))

    lead = publish(1, tier=1, symbols=["AMD"])
    copy = publish(2, tier=2, cluster_id=lead)
    other = publish(3)
    latest = publish(4, tier=3, cluster_id=lead)
    publish(5, tier=1, cluster_id=lead, status="noise")
    # One group crosses the first batch. Its lead must still follow the unrelated article.
    for i in range(101):
        store.add_news(article(f"copy{i}", "Release", published_at="2026-02-06T12:00:00Z", cluster_id=lead))

    def page(offset):
        (row,) = store.search_news(collapse=True, symbol="NVDA", limit=1, offset=offset)
        return row["id"], row["coverage"]

    assert [page(0), page(1)] == [(other, 0), (copy, 102)]
    store.set_news_status([copy], "noise")
    assert [page(0), page(1)] == [(latest, 101), (other, 0)]


def test_news_lead_keeps_equal_tier_and_time_ties_across_filters(store):
    at = "2026-02-01T12:00:00Z"
    first = store.add_news(article("first", "Release", published_at=at))
    last = store.add_news(article("last", "Release", published_at=at, cluster_id=first))
    for filters, expected in [({}, first), ({"since": at}, last), ({"since": at, "symbol": "NVDA"}, first)]:
        (story,) = store.search_news(collapse=True, **filters)
        assert (story["id"], story["coverage"], story["story_rank"]) == (expected, 1, 1)


def test_news_source_counts_include_noise_and_refresh_after_removal(store):
    assert store.news_sources() == []
    for i, source in enumerate(["wire", "feed", "wire"]):
        store.add_news(article(str(i), "Release", source=source, status="noise"))
    assert store.news_sources() == [{"source": "wire", "count": 2}, {"source": "feed", "count": 1}]
    store.purge_symbol_news("NVDA")
    assert store.news_sources() == []


def test_market_overview_matches_full_metrics_at_window_boundaries(demo_bars):
    for days in (1, 2, 6, 20, 21, 29, 30, 50, 60, 61, 199, 200, 201, 1000):
        bars = demo_bars["NVDA"][:days]
        full = market_metrics(bars, benchmark_bars=demo_bars["SPY"])
        shown = market_metrics(bars, overview=True)
        if full is None:
            assert shown is None
            continue
        for key in ("price", "prev_close", "change_pct", "trend"):
            assert shown[key] == full[key]
        assert shown["volatility"]["gauge"] == full["volatility"]["gauge"]
