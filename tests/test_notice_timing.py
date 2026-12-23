import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from support.notice_review import score

from advisor.notice_timing import session, weekly
from advisor.store import Store
from advisor.util import iso

MONDAY = datetime.fromisoformat("2026-12-21T14:30:00Z")


def test_first_publication_and_receipt_survive_restart_and_unknowns_never_become_zero(tmp_path, monkeypatch):
    clock = MONDAY
    monkeypatch.setattr("advisor.store.utcnow", lambda: clock)
    path = tmp_path / "isolated.sqlite3"
    store = Store(path)
    store.add_watch("ABC", "Example", None)
    clock += timedelta(seconds=12)
    uid = "sec:private-accession"
    ident = store.add_news(
        dict(uid=uid, source="sec", published_at=iso(MONDAY), title="Private", symbols=["ABC"])
    )
    store.notice_seen("sec", "private-accession", iso(clock), iso(clock))
    store.notice_seen("sec", "old", iso(MONDAY - timedelta(seconds=1)), iso(clock))
    for i, pub in enumerate([None, "2026-12-21", "2026-12-21T14:30:00", iso(clock + timedelta(seconds=1))]):
        store.notice_seen("agency", str(i), pub, iso(clock))
    store.close()
    clock += timedelta(seconds=20)
    store = Store(path)
    try:
        store.findings_read("ABC", [ident])
        clock += timedelta(seconds=8)
        store.findings_read("ABC", [ident])
        report = store.notice_report(clock)
        assert not any(text in json.dumps(report) for text in ["ABC", "Private", "private-accession"])
        groups = {r["group"]: r for r in report["weeks"]}
        assert groups["current"]["discovery"] == dict(n=1, median=12, p95=12)
        assert groups["current"]["reading"] == dict(n=1, median=32, p95=32)
        assert groups["backlog"]["discovery"]["median"] == 13
        assert groups["backlog"]["reading"]["n"] == 0
        assert groups["unknown"]["count"] == 4 and groups["unknown"]["discovery"]["p95"] is None
    finally:
        store.close()


def test_ny_week_nearest_rank_and_read_denominator():
    rows = [
        dict(
            source="ir",
            published_at=iso(MONDAY),
            detected_at=iso(MONDAY + timedelta(seconds=i)),
            backlog=0,
            judged_at=iso(MONDAY + timedelta(seconds=i + 1)) if i % 2 else None,
        )
        for i in range(1, 21)
    ]
    rows.append(
        dict(rows[0], published_at="2026-12-21T02:00:00Z", detected_at="2026-12-21T02:00:12Z", judged_at=None)
    )
    current, prior = weekly(rows, MONDAY + timedelta(minutes=1))["weeks"]
    assert current["discovery"] == dict(n=20, median=10.5, p95=19)
    assert current["reading"] == dict(n=10, median=11, p95=20)
    assert current["session"] == "regular" and prior["session"] == "closed" and prior["start"] == "2026-12-14"
    assert session(MONDAY - timedelta(seconds=1)) == "pre"
    assert session(MONDAY + timedelta(hours=7)) == "post"


def test_manual_review_excludes_examples_and_distinguishes_missing_from_wrong(tmp_path):
    template = Path(__file__).resolve().parents[1] / "docs" / "notice-review.csv"
    assert score(template)["missed"]["wilson95"] is None
    sample = tmp_path / "example.csv"
    sample.write_text(
        template.read_text()
        + """https://example.org/a,A,A,x,2026-12-20,no
https://example.org/b,A,B,x,2026-12-21,no
https://example.org/c,A,MISSING,x,2026-12-21,no
https://example.org/d,A,B,x,2026-12-21,yes
"""
    )
    report = score(sample)
    assert report["n"] == 3
    assert report["wrong"] == dict(count=1, n=2, wilson95=[0.094531, 0.905469])
    assert report["missed"] == dict(count=1, n=3, wilson95=[0.061492, 0.79234])
    sample.write_text(sample.read_text() + "https://example.org/a,A,B,x,2026-12-20,no\n")
    with pytest.raises(ValueError):
        score(sample)


async def test_signed_timing_includes_late_detections_but_never_reopens_trading(store, monkeypatch):
    from test_event_watch import ARM, NOW, ROW

    from advisor.event_watch import EventWatcher

    monkeypatch.setattr("advisor.event_watch.utcnow", lambda: NOW)
    rows = []

    class Filings:
        async def event_rows(self, _):
            return list(rows)

        async def primary_document(self, *_):
            pytest.fail("Late evidence must never be read for orders")

    async def emit(*_):
        pytest.fail("No decision can be made on a late filing")

    watcher = EventWatcher(
        Filings(), None, None, armed=lambda: [ARM], on_result=emit, observe=store.notice_seen
    )
    try:
        for attempt in range(3):
            if attempt == 1:
                rows.append(ROW | {"acceptanceDateTime": iso(NOW - timedelta(seconds=91))})
            await watcher._poll(("sec_filing", "0001045810"), [ARM])
        assert not watcher._reading and not watcher._seen
        [group] = store.notice_report(NOW)["weeks"]
        assert group["discovery"] == dict(n=1, median=91, p95=91)
        assert group["reading"]["n"] == 0
    finally:
        await watcher.close()


def test_sec_normalized_time_never_implies_a_measured_delay_for_an_unzoned_acceptance(store, monkeypatch):
    from advisor.sources.sec import Sec

    monkeypatch.setattr("advisor.store.utcnow", lambda: MONDAY)
    row = dict(
        form="10-Q",
        accessionNumber="1",
        filingDate="2026-12-21",
        primaryDocument="filing.htm",
        acceptanceDateTime="2026-12-21",
    )
    article = Sec(None, store, "test")._article("ABC", "1", "Example", row, MONDAY)
    store.add_news(article)
    [group] = store.notice_report(MONDAY)["weeks"]
    assert group["group"] == "unknown" and group["discovery"]["n"] == 0


@pytest.mark.parametrize("listed", [True, False])
def test_watchlist_backfill_cannot_raise_current_latency(tmp_path, monkeypatch, listed):
    clock = MONDAY
    monkeypatch.setattr("advisor.store.utcnow", lambda: clock)
    store = Store(tmp_path / "local.sqlite3")
    try:
        store.add_watch("OLD", "Old", None)
        clock += timedelta(days=5)
        if listed:
            store.add_watch("NEW", "New", None)
        for symbol, age in (("NEW", 172800), ("OLD", 12)):
            store.add_news(
                dict(
                    uid="sec:" + symbol,
                    source="sec",
                    published_at=iso(clock - timedelta(seconds=age)),
                    title="Filing",
                    symbols=[symbol],
                )
            )
        rows = store.notice_report(clock)["weeks"]
        assert sum(r["count"] for r in rows if r["group"] == "current") == 1
        current = next(r for r in rows if r["group"] == "current")
        assert current["discovery"] == dict(n=1, median=12, p95=12)
        backlog = next(r for r in rows if r["group"] == "backlog")
        assert backlog["discovery"] == dict(n=1, median=172800, p95=172800)
        assert backlog["missing_added"] == int(not listed)
    finally:
        store.close()
