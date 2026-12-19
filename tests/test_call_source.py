"""Public-domain search receipts and permission boundaries. Everything here runs offline."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from test_checkpoint_reviews import DUE, bundle, event, save
from test_checkpoint_reviews import app as app
from test_disclosure_evidence import CALL

from advisor import call_source
from advisor.call_source import Original, Sources
from advisor.llm import Receipt
from advisor.pagereader import Page
from advisor.sources import publications


@pytest.mark.parametrize(
    "issue",
    [
        "",
        "foreign",
        "token",
        "no_receipt",
        "redirect",
        "pdf",
        "invented_pdf",
        "partial",
        "other_quarter",
        "post_call",
        "changed",
        "off",
        "no_tools",
    ],
)
async def test_search_is_only_a_lead_and_never_replaces_the_actual_transcript(app, monkeypatch, issue):
    monkeypatch.setattr(app, "config", replace(app.config, demo=False))
    monkeypatch.setattr(call_source, "utcnow", lambda: DUE)
    monkeypatch.setattr(app.llm, "can_use_tools", issue != "no_tools", raising=False)
    monkeypatch.setitem(publications.IR_FEEDS, "TEST", "https://investors.example.invalid/news/rss")
    point = event(when="业绩稿与电话会完整问答齐备后复核")
    a = app.store.advisory(save(app, point))
    b = bundle()
    calls = app.reviews.reader.calls
    url = "https://investors.example.invalid/results/main"
    pdf = url + ".pdf" if issue in ("pdf", "invented_pdf") else ""
    if issue == "foreign":
        url = url.replace(".invalid/", ".invalid.elsewhere.invalid/")
    if issue == "token":
        url += "?token=not-a-key"
    receipt = Receipt("fake", (), 0.1, 0, pages_read=() if issue == "no_receipt" else (url,))

    async def search(schema, *, user, task):
        assert task == "checkpoint_source" and schema is Sources
        assert json.loads(user) == dict(issuer="TEST", period="2031Q1", domain="investors.example.invalid")
        if issue == "changed":
            app.reviews.reader.clear()
        return Sources(originals=[Original(page=url, pdf=pdf)]), receipt

    agent = AsyncMock(side_effect=search)
    monkeypatch.setattr(app.llm, "answer", agent)
    index = f"Transcript ({pdf})" if issue == "pdf" else "Investor relations"
    monkeypatch.setattr(app.pages, "fetch", AsyncMock(return_value=Page(url, index, False)))
    content = CALL
    if issue == "post_call":
        content = "Post-earnings analyst call\n" + CALL
    if issue == "other_quarter":
        content = CALL.replace("2031", "2030")
    text = Page("https://other.invalid" if issue == "redirect" else pdf or url, content, issue == "partial")
    read = AsyncMock(return_value=text)
    monkeypatch.setattr(publications, "publication", read)
    if issue == "off":
        app.settings.update({"team": {"permissions": {"researcher": {"web": False}}}})
    for _ in range(2):
        calls.seek(app.reviews, a, point, b, DUE)
    await asyncio.gather(*list(app._tasks))
    calls.attach(b, point)
    if issue in {"off", "no_tools"}:
        agent.assert_not_awaited()
    else:
        agent.assert_awaited_once()
    if issue in {"foreign", "token", "no_receipt", "invented_pdf", "changed", "off", "no_tools"}:
        read.assert_not_awaited()
    if issue in {"", "pdf"}:
        assert b.complete("call") and b.documents[-1]["url"] == (pdf or url)
        record = app.store.cache_get(calls._key(b))
        assert set(record) == {"attempts", "at", "sha256", "url"}
        assert "text" not in record
        app.reviews.reader.clear()
        b = bundle()
        calls.seek(app.reviews, a, point, b, DUE + timedelta(seconds=3))
        await asyncio.gather(*list(app._tasks))
        calls.attach(b, point)
        assert b.complete("call")
        app.reviews.reader.clear()
        read.side_effect = TimeoutError()
        read.reset_mock()
        for delay in (10, 15, 100):
            now = DUE + timedelta(seconds=delay)
            monkeypatch.setattr(call_source, "utcnow", lambda now=now: now)
            calls.seek(app.reviews, a, point, bundle(), now)
            await asyncio.gather(*list(app._tasks))
        read.assert_awaited_once()
        agent.assert_awaited_once()
    else:
        assert not b.complete("call")
    assert not app.store.plan_states(a["id"]) and not calls.running
    app.llm.structured.assert_not_awaited()


async def test_source_search_budget_persists_without_persisting_model_output(app, monkeypatch):
    monkeypatch.setattr(app, "config", replace(app.config, demo=False))
    monkeypatch.setattr(app.llm, "can_use_tools", True, raising=False)
    monkeypatch.setitem(publications.IR_FEEDS, "TEST", "https://investors.example.invalid/news/rss")
    point = event(when="电话会后")
    a = app.store.advisory(save(app, point))
    calls = app.reviews.reader.calls
    lookup = AsyncMock(return_value=(Sources(), Receipt("fake", (), 0.1, 0)))
    monkeypatch.setattr(app.llm, "answer", lookup)
    for minutes, attempted in [(0, 1), (5, 1), (239, 1), (240, 2), (900, 2)]:
        now = DUE + timedelta(minutes=minutes)
        monkeypatch.setattr(call_source, "utcnow", lambda now=now: now)
        calls.seek(app.reviews, a, point, bundle(), now)
        await asyncio.gather(*list(app._tasks))
        assert lookup.await_count == attempted
        app.reviews.reader.clear()
