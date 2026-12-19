"""Scheduled SEC submissions are fresh, paced and separate from other sources."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from itertools import pairwise

import httpx
import pytest

from advisor.sources import Http, SourceError
from advisor.sources import sec as sec_source
from advisor.sources.sec import Sec

SINCE = datetime(2025, 1, 1, tzinfo=UTC)


def submissions(number: int) -> dict:
    return {
        "name": "Example Inc.",
        "filings": {
            "recent": {
                "accessionNumber": [f"0000000001-25-{number:06d}"],
                "acceptanceDateTime": ["2025-01-02T12:00:00Z"],
                "filingDate": ["2025-01-02"],
                "form": ["8-K"],
                "items": ["2.02"],
                "primaryDocument": ["8k.htm"],
            },
        },
    }


async def test_sec_schedule_reads_new_filings_and_replaces_the_research_cache(store):
    requests = 0

    def read(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        assert request.url.path == "/submissions/CIK0000000001.json"
        if requests == 3:
            return httpx.Response(403)
        if requests == 4:
            return httpx.Response(200, json={})
        return httpx.Response(200, json=submissions(requests))

    http = Http("test-agent", transport=httpx.MockTransport(read))
    sec = Sec(http, store, "test-agent")
    try:
        first = await sec.company("EX", "0000000001", SINCE, refresh=True)
        second = await sec.company("EX", "0000000001", SINCE, refresh=True)
        assert first["articles"][0]["uid"] == "sec:0000000001-25-000001"
        assert second["articles"][0]["uid"] == "sec:0000000001-25-000002"
        assert await sec.company("EX", "0000000001", SINCE) == second
        assert requests == 2

        with pytest.raises(SourceError) as refusal:
            await sec.company("EX", "0000000001", SINCE, refresh=True)
        assert refusal.value.status == 403
        with pytest.raises(SourceError, match="missing recent filings"):
            await sec.company("EX", "0000000001", SINCE, refresh=True)
        assert await sec.company("EX", "0000000001", SINCE) == second
        assert requests == 4
    finally:
        await http.close()


async def test_sec_limits_large_batches_without_holding_the_shared_http_client(store, monkeypatch):
    now = 0.0
    early_wake = True
    grants: list[float] = []
    starts: list[float] = []
    four_started, release = asyncio.Event(), asyncio.Event()

    async def wait_for_slot(delay: float) -> None:
        nonlocal now, early_wake
        now += delay / 2 if early_wake else delay
        early_wake = False
        await asyncio.sleep(0)

    monkeypatch.setattr(sec_source, "monotonic", lambda: now)
    monkeypatch.setattr(sec_source, "sleep", wait_for_slot)

    async def read(request: httpx.Request) -> httpx.Response:
        if request.url.host != "data.sec.gov":
            return httpx.Response(200, json={"other": True})
        starts.append(now)
        if len(starts) == 4:
            four_started.set()
        await release.wait()
        return httpx.Response(200, json=submissions(1))

    http = Http("test-agent", transport=httpx.MockTransport(read))
    get_json = http.get_json

    async def record_grant(url, *, source, **kwargs):
        if source == "sec":
            grants.append(now)
        return await get_json(url, source=source, **kwargs)

    monkeypatch.setattr(http, "get_json", record_grant)
    sec = Sec(http, store, "test-agent")
    calls = [
        asyncio.create_task(sec.company(f"EX{i}", f"{i:010d}", SINCE, refresh=True)) for i in range(1, 9)
    ]
    try:
        # The waits below end as soon as what they wait for has happened: a busy machine gets long.
        await asyncio.wait_for(four_started.wait(), timeout=20)
        other = await asyncio.wait_for(http.get_json("https://news.example/", source="other"), timeout=10)
        assert other == {"other": True}
        # Waiting longer than one start slot cannot admit a fifth request with all four in flight.
        now += 0.25
        await asyncio.sleep(0)
        assert len(starts) == 4
        release.set()
        await asyncio.wait_for(asyncio.gather(*calls), timeout=20)
        assert len(starts) == 8
        # HTTPX builds requests between these boundaries. A stall there in real time needn't mean
        # the limiter granted two starts too close together. Here only the SEC clock advances.
        assert starts == grants
        assert all(later - earlier >= 0.2 - 1e-12 for earlier, later in pairwise(grants))
    finally:
        for call in calls:
            if not call.done():
                call.cancel()
        await asyncio.gather(*calls, return_exceptions=True)
        await http.close()
