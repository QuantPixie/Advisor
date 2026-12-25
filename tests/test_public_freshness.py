"""Synthetic release checks for the read-only display. No model or live service."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from public_research import editions, localization
from public_research.localization import Languages, static
from public_research.presentation import read, stories, write
from public_research.translation import identity, issue
from public_research.translator import alternative, protect, restore


def test_filing_identifiers_and_sold_equipment_keep_their_meaning_without_weakening_sign_checks():
    text = "Company-4 notified Individual‑7 about a -5% change."
    protected, tags = protect(text, 1)
    assert list(tags.values()) == ["Company-4", "Individual‑7", "-5%"]
    assert restore(protected, tags) == text
    assert issue("The change is -5%", "变动为5%", "zh") == "sign"
    assert "equipment previously purchased by customers" in alternative("适用于已售设备。", "en")


def test_only_standalone_market_caps_use_the_product_template_without_inference():
    engine = Languages({})
    for display, expected in (
        ("市值约 4.137 万亿美元", "$4.137 trillion"),
        ("市值约 350 亿美元", "$35 billion"),
        ("市值约 1200 万美元", "$12 million"),
        ("市值约 98 美元", "$98"),
    ):
        assert engine.line(display, "en", True, "note") == "Market cap about " + expected
    assert not engine.pending
    for text in ("市值约 4 亿美元以下", "市值约 2 亿元", "市值约 2 亿美元，等待披露"):
        assert static(text, "en") is None


def test_the_neutral_title_of_a_report_needs_no_translator():
    engine = Languages({})
    assert engine.line("苹果研判更新", "en", True, "headline") == "Apple research update"
    assert engine.line("NVIDIA research update", "zh", True, "headline") == "英伟达研判更新"
    assert not engine.pending


def test_reuse_binds_both_texts_language_privacy_scope_and_the_active_rules(tmp_path, monkeypatch):
    state, stage, view = [tmp_path / p for p in ("state", "stage", "out")]
    for folder in (state, stage, view):
        folder.mkdir()
    source = "工厂产量增长12%。"
    target = "Factory production rose 12%."
    key = identity(source, "en")
    first = Languages({key: target})
    assert first.fragment(source, "en", False) == target
    manifest = {"files": {"index": "1" * 64}, "asof": 25}
    write(stage, ".reviewed", {"database": "a" * 64})
    write(view, "current", manifest)
    editions.accept(state, stage, view, manifest, first.verified)
    prior = editions.approved_phrases(state, view)
    assert prior == first.verified
    assert all(source not in f.read_text() and target not in f.read_text() for f in state.iterdir())
    calls = []
    gate = localization.issue

    def watch(*args):
        calls.append(args)
        return gate(*args)

    monkeypatch.setattr(localization, "issue", watch)
    same = Languages({key: target}, prior=prior)
    assert same.fragment(source, "en", False) == target
    assert not calls
    assert same.fragment(source, "en", True) == target
    assert len(calls) == 1
    altered = Languages({key: "Factory production rose 21%."}, prior=prior)
    assert not altered.fragment(source, "en", False) and altered.errors[key] == "numbers"
    assert not altered.verified
    for lang, text in [("en", source + "。"), ("zh", source)]:
        new = Languages({identity(text, lang): target}, prior=prior)
        count = len(calls)
        new.fragment(text, lang, False)
        assert len(calls) == count + 1
    with monkeypatch.context() as changes:
        changes.setattr(editions, "_rules", lambda: "changed")
        assert not editions.approved_phrases(state, view)
    write(view, "current", {"files": {}})
    assert not editions.approved_phrases(state, view)
    write(view, "current", manifest)
    write(state, "phrases", [*prior, "invalid"])
    assert not editions.approved_phrases(state, view)


async def test_story_evidence_is_shared_only_within_one_symbol_cluster_and_day(tmp_path):
    articles = [
        {
            "id": i,
            "cluster_id": group,
            "symbols": [symbol],
            "published_at": date + "T10:30:00Z",
            "content": "text",
        }
        for i, (group, symbol, date) in enumerate(
            [
                (1, "NVDA", "2025-10-10"),
                (1, "NVDA", "2025-10-10"),
                (1, "AAPL", "2025-10-10"),
                (1, "NVDA", "2025-10-11"),
                (2, "NVDA", "2025-10-10"),
                (1, "NVDA", "2025-10-10"),
            ],
            1,
        )
    ]
    linked = {"id": 7, "news_ids": [6], "context": {"signals": {"score": 87}}, "created_at": "2025-10-10"}
    store = SimpleNamespace(
        search_news=lambda **kwargs: articles,
        query=lambda sql: articles,
        news_sources=lambda: [],
        advisories=lambda symbol, limit: [linked] if symbol == "NVDA" else [],
        company_facts=lambda symbol, limit: [],
    )
    calls = AsyncMock(side_effect=[{"score": i} for i in range(4)])
    engine = SimpleNamespace(
        store=store,
        advisory_card=lambda r: {"id": r["id"]},
        analyst=SimpleNamespace(signals=calls),
        research=SimpleNamespace(snapshot=AsyncMock(return_value={})),
    )
    await stories(engine, tmp_path, {})
    assert calls.await_count == 4
    assert [read(tmp_path, f"stories-{i}")[0]["signals"]["score"] for i in range(1, 7)] == [0, 0, 1, 2, 3, 87]
    assert len(calls.await_args_list[0].args[3]) == 5
    assert read(tmp_path, "stories-6")[0]["advisories"] == [{"id": 7}]
