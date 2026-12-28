"""The public record must be reproducible from the same reviewed reports, losses included."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from advisor.util import iso
from public_research.bundle import expected, seal
from public_research.delivery import Publisher, TemporaryFailure
from public_research.presentation import write
from public_research.results import acknowledge, activate, assembled, check_record, pages, receipts, results


def stamp(text):
    return int(datetime.fromisoformat(text + "+00:00").timestamp())


def report(at, number=1, **changes):
    return {
        "symbol": "NVDA",
        "created_at": iso(datetime.fromtimestamp(at, UTC)),
        "id": number,
        "stance": "buy",
        "headline": "Not a result field",
        "data_mode": "none",
        **changes,
    }


def daily():
    # The day after Thanksgiving is a short session. The next Monday is the 30th.
    dates = ["2026-11-27", "2026-11-30", *[f"2026-12-{day:02}" for day in (1, 2, 3, 4, 7, 8)]]
    return {
        symbol: [[day, 0, 0, 0, price, 0] for day, price in zip(dates, values, strict=True)]
        for symbol, values in {
            "SPY": (100, 100, 100, 100, 100, 101, 102, 104),
            "NVDA": (80, 100, 99, 98, 97, 102, 96, 105),
        }.items()
    }


def test_post_publication_return_starts_strictly_after_receipt_even_on_a_short_day(tmp_path):
    start, at, close = (stamp("2026-11-27T" + clock) for clock in ("14:00", "17:59", "18:00"))
    tmp_path = tmp_path / "receipts"
    activate(tmp_path, start)
    ledger = [report(start - 1), report(at, 2)]
    now = stamp("2026-12-08T14:00")
    history, waiting = results(ledger, daily(), now, receipts(tmp_path))["rows"]
    assert history["confirmed"] is None and history["windows"][0][:2] == ["2026-11-27", "2026-12-04"]
    assert waiting["confirmed"] == 0 and not waiting["windows"]
    acknowledge(tmp_path, [history, waiting], close)
    acknowledge(tmp_path, [history, waiting], close + 3600)
    saved = receipts(tmp_path)
    assert len(saved["confirmed"]) == 1
    encoded = (tmp_path / "confirmed.json").read_text()
    assert "NVDA" not in encoded and "headline" not in encoded
    # A new public number for the same report must not renew the start.
    ledger[1]["id"] = 14
    shown = results(ledger, daily(), now, saved)
    check_record(shown, ledger)
    older, newer = shown["rows"]
    assert older == history and newer["id"] == 14 and newer["confirmed"] == close
    week, month, quarter = newer["windows"]
    assert week[:2] == ["2026-11-30", "2026-12-07"] and not week[-1]
    assert week[2:4] == pytest.approx([-4, 2]) and month is quarter is None
    assert results(ledger, daily(), stamp("2026-12-07T23:00"), saved)["rows"][1]["windows"][0] is None
    # Remove a call completely, retain only the count of absent records, then restore it.
    acknowledge(tmp_path, shown["rows"], now)
    saved = receipts(tmp_path)
    absent = results(ledger[:1], daily(), now, saved)
    assert absent["absent"]["forward"] == {"total": 1, "paired": [1, 0, 0], "behind": [1, 0, 0]}
    assert absent["rows"] == [history]
    assert results([], daily(), now, saved)["absent"]["history"]["total"] == 1
    assert "NVDA" not in json.dumps(results([], daily(), now, saved))
    assert results(ledger, daily(), now, saved) == shown
    assert results([ledger[1] | {"stance": "avoid"}], daily(), now, saved)["rows"][0]["confirmed"] == 0


def test_full_record_never_shifts_a_missing_day_or_drops_a_loss():
    first = datetime(2026, 11, 27, 18, 30, tzinfo=UTC)
    ledger = [report(int((first + timedelta(seconds=i)).timestamp()), i + 1) for i in range(91)]
    now = stamp("2026-12-08T14:00")
    record = results(ledger, daily(), now, {})
    check_record(record, ledger)
    assert len(record["rows"]) == 91
    assert all(row["windows"][0][2] < row["windows"][0][3] for row in record["rows"])
    assert "headline" not in json.dumps(record)
    for symbol, end in [("SPY", 3), ("NVDA", 2)]:
        series = daily()
        series[symbol].pop(-2)
        week = results(ledger[:1], series, now, {})["rows"][0]["windows"][0]
        assert week[1] == "2026-12-07" and week[end] is None
    series = daily()
    for bars in series.values():
        bars.pop(3)
    week = results(ledger[:1], series, now, {})["rows"][0]["windows"][0]
    assert week[:2] == ["2026-11-30", "2026-12-07"] and week[-1] is True
    for value in (None, 0, -1, float("nan")):
        series = daily()
        series["SPY"][3][4] = value
        assert results(ledger[:1], series, now, {})["rows"][0]["windows"][0][-1] is True
    series = daily()
    series["NVDA"].append(series["NVDA"][-2])
    assert results(ledger[:1], series, now, {})["rows"][0]["windows"][0][2] is None
    with pytest.raises(ValueError, match="missing research"):
        check_record(record | {"rows": record["rows"][1:]}, ledger)
    record["rows"][0]["extra"] = "not for display"
    with pytest.raises(ValueError, match="unexpected result"):
        check_record(record, ledger)


def test_only_an_acknowledged_signed_edition_sets_the_clock(tmp_path, monkeypatch):
    folder, stage, display = (tmp_path / name for name in ("receipts", "stage", "display"))
    for path in (stage, display):
        path.mkdir(mode=0o700)
    clock = stamp("2026-12-10T17:00")
    activate(folder, clock)
    monkeypatch.setattr("public_research.delivery.time.time", lambda: clock)
    key = Ed25519PrivateKey.generate()
    fail = False
    sent = []

    def receive(request):
        body = json.loads(gzip.decompress(request.content))
        sent.append(body["op"])
        if body["op"] == "begin":
            return httpx.Response(200, json=list(body["files"]))
        return httpx.Response(503 if fail and body["op"] == "commit" else 204)

    def edition(rows):
        index = {
            "asof": clock,
            "symbols": ["NVDA"],
            "reports": {"NVDA": len(rows)},
            "buckets": [],
            "batches": [],
        }
        record = results(rows, daily(), clock, receipts(folder))
        for name in expected(index):
            item = {}
            if name == "index":
                item = index
            elif name.endswith("-scorecard"):
                item = {"record": record}
            elif "-report-" in name:
                item = rows[int(name.split("-")[-1]) - 1]
            write(stage, name, item)
        seal(stage, display)
        return record

    with httpx.Client(transport=httpx.MockTransport(receive)) as client:
        publisher = Publisher(client, key, confirmations=folder)
        edition([])
        with pytest.raises(ValueError, match="publisher needs"):
            Publisher(client, key).library(display)
        assert not sent
        for score in ("zh-scorecard", "en-scorecard"):
            write(stage, score, {"groups": []})
        seal(stage, display)
        with pytest.raises(ValueError, match="render with"):
            publisher.library(display)
        assert not sent
        edition([])
        publisher.library(display)
        assert receipts(folder) == {"since": clock, "confirmed": {}, "last": {}}
        Publisher(client, key, confirmations=folder).library(display)  # restart on activation edition
        clock += 10
        rows = [report(clock - 1)]
        original = edition(rows)
        fail = True
        with pytest.raises(TemporaryFailure):
            publisher.library(display)
        assert not receipts(folder)["confirmed"]
        fail, clock = False, clock + 35
        publisher.library(display)
        assert list(receipts(folder)["confirmed"].values()) == [clock]
        assert original["rows"][0]["confirmed"] == 0
        assert edition(rows)["rows"][0]["confirmed"] == clock
        # Different languages may not cherry-pick different outcomes.
        write(stage, "zh-scorecard", {"record": original})
        with pytest.raises(ValueError, match="inconsistent"):
            seal(stage, display)
        (folder / "confirmed.json").write_text('{"since":"bad"}')
        with pytest.raises(ValueError, match="invalid publication"):
            receipts(folder)
        sent.clear()
        (folder / "confirmed.json").unlink()
        with pytest.raises(ValueError, match="missing receipt"):
            Publisher(client, key, confirmations=folder).library(display)
        assert not sent
        with pytest.raises(ValueError, match="missing receipt"):
            edition(rows)
        with pytest.raises(FileExistsError):
            activate(folder, clock)


def test_results_cross_a_page_boundary_without_omission_or_mixing_editions(tmp_path):
    first = stamp("2026-11-27T13:00")
    now = stamp("2026-12-08T14:00")
    ledger = [report(first + i, i + 1) for i in range(1025)]
    original = results(ledger, daily(), now, {})
    head, part = pages(original)
    assert len(part["rows"]) == 1 and assembled(head, [part]) == original
    with pytest.raises(ValueError, match="inconsistent result pages"):
        assembled(head, [part | {"asof": now - 1}])
    index = {
        "asof": now,
        "symbols": ["NVDA"],
        "reports": {"NVDA": len(ledger)},
        "buckets": [],
        "batches": [],
        "result_parts": 1,
        "languages": ["en", "zh"],
    }
    stage = tmp_path / "stage"
    stage.mkdir()
    for name in expected(index):
        value = {}
        if name == "index":
            value = index
        elif name.endswith("-scorecard"):
            value = {"record": head}
        elif name == "results-1":
            value = part
        elif "-report-" in name:
            value = ledger[int(name.split("-")[-1]) - 1]
        write(stage, name, value)
    assert "results-1" in seal(stage, tmp_path)["files"]
    part["rows"][0]["id"] = 1
    write(stage, "results-1", part)
    with pytest.raises(ValueError, match="does not match"):
        seal(stage, tmp_path)


@pytest.mark.parametrize("published", [None, [53, -5, 1, 6, -8, 9]])
def test_an_older_render_cannot_send_a_different_forecast_after_another_commit(
    tmp_path, monkeypatch, published
):
    """Another edition crossed the publication boundary after this render read its receipts."""
    from advisor.analytics.outlook import BANDS

    clock = stamp("2026-12-10T17:00")
    monkeypatch.setattr("public_research.delivery.time.time", lambda: clock)
    folder, stage, display = (tmp_path / name for name in ("receipts", "stage", "display"))
    for path in (stage, display):
        path.mkdir(mode=0o700)
    activate(folder, clock - 90)
    current = report(clock - 60)
    proposal = [63, -5, 1, 6, -8, 9]
    pending = results([current | {"prediction": proposal}], {}, clock, receipts(folder))
    index = {"asof": clock, "symbols": ["NVDA"], "reports": {"NVDA": 1}, "buckets": [], "batches": []}
    for name in expected(index):
        data = {}
        if name == "index":
            data = index
        elif name.endswith("-scorecard"):
            data = {"record": pending}
        elif "-report-" in name:
            data = current | {"analysis": {"outlook": dict(zip(BANDS, proposal, strict=True))}}
        write(stage, name, data)
    seal(stage, display)
    first = results([current | {"prediction": published}], {}, clock, receipts(folder))
    acknowledge(folder, first["rows"], clock)
    before = receipts(folder)

    def unexpected(request):
        pytest.fail("publisher must check forecast fingerprints before sending")

    with httpx.Client(transport=httpx.MockTransport(unexpected)) as client:
        publisher = Publisher(client, Ed25519PrivateKey.generate(), confirmations=folder)
        with pytest.raises(ValueError, match="cannot amend"):
            publisher.library(display)
    assert receipts(folder) == before
