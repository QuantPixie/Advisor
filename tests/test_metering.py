"""Request receipts, cache denominators and migration of the original call ledger."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from advisor import engine, metering, pricing, spending
from advisor.decision_wire import decision_usage
from advisor.jev import Jev
from advisor.opencodex import Opencodex
from advisor.store import Store


def test_responses_chat_and_decision_input_is_partitioned_exactly_once():
    details = {
        "cached_tokens": 60,
        "cache_write_tokens": 15,
        "cache_write_tokens_details": {"ttl_30m_tokens": 5, "ttl_12h_tokens": 10},
    }
    response = {"input_tokens": 100, "input_tokens_details": details}
    usage = metering.openai_usage(
        response | {"output_tokens": 25, "output_tokens_details": {"reasoning_tokens": 20}}
    )
    assert tuple(usage[key] for key in metering.SPLIT) == (25, 25, 60, 15)
    assert usage["tokens"] == 125
    assert usage["reasoning_tokens"] == 20
    assert usage["cache_write_30m_tokens"] == 5
    assert usage["cache_write_12h_tokens"] == 10
    assert usage["cache_source"] == "observed"
    assert (
        metering.openai_usage(
            {
                "prompt_tokens": 100,
                "prompt_tokens_details": details,
                "completion_tokens": 25,
                "completion_tokens_details": {"reasoning_tokens": 20},
            },
            chat=True,
        )
        == usage
    )
    decision = decision_usage("openai", {"usage": response})
    assert decision["tokens"] == 100 and decision["input_tokens"] == 25
    assert decision["output_tokens"] == 0 and decision["cache_read_tokens"] == 60
    for invalid in (
        {"cached_tokens": True},
        {"cached_tokens": -1},
        {"cached_tokens": 90, "cache_write_tokens": 20},
        {},
    ):
        parts = metering.openai_usage({"input_tokens": 100, "input_tokens_details": invalid})
        assert parts["input_tokens"] == 100 and parts["cache_source"] == "unknown"
        assert parts["cache_read_tokens"] is parts["cache_write_tokens"] is None


def test_openai_reported_total_survives_missing_and_inconsistent_splits():
    usage = {"input_tokens": 100, "total_tokens": 125}
    assert metering.openai_usage(usage)["tokens"] == 125
    assert metering.openai_usage(usage | {"output_tokens": 10})["tokens"] == 125
    assert metering.openai_usage({"total_tokens": 0}, chat=True)["tokens"] == 0
    assert metering.openai_usage({"input_tokens": 100})["tokens"] is None
    for invalid in (-1, True, 2**63):
        partial = {"prompt_tokens": 100, "total_tokens": invalid}
        assert metering.openai_usage(partial, chat=True)["tokens"] is None
        assert metering.openai_usage(partial | {"completion_tokens": 25}, chat=True)["tokens"] == 125


def test_harness_model_totals_reconcile_once_and_only_store_receipt_fields():
    store = Store(":memory:")
    first = {
        "model": "vendor-p123abc/claude-sonnet-5-5",
        "input_tokens": 20,
        "output_tokens": 10,
        "cache_read_tokens": 6,
        "cache_write_tokens": 4,
        "cache_source": "observed",
        "reasoning_tokens": 7,
        "fast": "yes",
        "prompt": "private question",
        "conversation": "private thread",
        "request_index": 0,
    }
    second = {"model": "claude-haiku-5-5", "tokens": 15, "input_tokens": 10, "output_tokens": 5}
    last = {"model": "other", "input_tokens": 3, "tokens": None, "output_tokens": False}
    store.add_model_call(
        {
            "model": "judge",
            "task": "analysis",
            "state": "ok",
            "backend": "claude",
            "tokens": 62,
            "model_requests": [first, second, last, {"model": "private text"}, None],
        }
    )
    stored = store.scalar("SELECT model_requests FROM model_calls")
    assert "private" not in stored and "p123abc" not in stored
    parts = json.loads(stored)
    assert len(parts) == 3 and all(part["aggregate"] for part in parts)
    assert parts[0]["tokens"] == 40 and parts[0]["reasoning_tokens"] == 7
    assert "request_index" not in parts[0] and "fast" not in parts[0]
    assert "tokens" not in parts[2] and "output_tokens" not in parts[2]
    report = spending.report(store, 7, "UTC")
    assert report["totals"]["tokens"] == 62
    assert report["totals"]["unpriced_tokens"] == 7
    assert report["totals"]["cost"] == pytest.approx(
        pricing.cost("claude-sonnet-5-5", 20, 10, 6, 4) + pricing.cost("claude-haiku-5-5", 10, 5, 0, 0)
    )
    assert report["cache"]["requests"] == 3 and report["cache"]["first_read_rate"] is None
    store.close()


def test_aggregate_does_not_infer_fast_from_a_route():
    store = Store(":memory:")
    model = "gpt-6.3-astra--fast"
    part = {"model": model, "input_tokens": 10, "output_tokens": 5}
    store.add_model_call({"model": model, "task": "analysis", "state": "ok", "model_requests": [part]})
    report = spending.report(store, 7, "UTC")
    assert report["totals"]["unpriced_tokens"] == report["totals"]["tokens"] == 15
    assert report["cache"]["routes"][0]["fast"] is None
    store.close()


def test_long_context_ttl_and_fast_are_priced_per_request():
    model = "combo/gpt-6.3-astra"
    assert pricing.cost(model, 100_000, 10, 171_980, 20, write_12h=5) == pytest.approx(
        (100_000 * 8 + 10 * 40 + 171_980 * 0.4 + 15 * 10 + 5 * 20) / 1e6
    )
    assert pricing.cost(model + "--fast", 100_001, 10, 171_980, 20, write_12h=5) == pytest.approx(
        (100_001 * 32 + 10 * 120 + 171_980 * 1.6 + 15 * 40 + 5 * 80) / 1e6
    )
    assert pricing.cost("claude-opus-5-5", 0, 0, 0, 100, write_1h=25) == pytest.approx(
        (75 * 5 + 25 * 8) / 1e6
    )
    assert pricing.cost("gpt-6.3-astra", 10, 11, 0, 0, write_12h=20) is None
    assert pricing.cost("claude-haiku-5-5", 100_001, 0, 0, 0) == pytest.approx(100_001 * 0.5 / 1e6)


def test_ordinary_proxy_combo_keeps_attempts_and_counts_observed_zero(monkeypatch):
    store = Store(":memory:")
    model = "combo/gpt-6.2-sol"
    proxy = Opencodex.__new__(Opencodex)
    proxy._billing = {"vendor-p123abc": "subscription"}
    common = {
        "conversationId": "0" * 32,  # ocx stores a digest of the thread it filtered on
        "requestedModel": model,
        "servedModel": "gpt-6.3-astra",
        "provider": "vendor-p123abc",
        "requestBody": "private question",
        "accountLogLabel": "private account",
        "tierOutcome": {"fastOutcome": "downgraded"},
        "cacheProvenance": "observed",
    }
    usage = {
        "inputTokens": 150_000,
        "cacheReadInputTokens": 0,
        "cacheCreationInputTokens": 0,
        "outputTokens": 12,
        "reasoningOutputTokens": 5,
    }
    first = common | {"timestamp": 1, "requestId": "first", "usage": usage, "firstOutputMs": 120}
    second = common | {
        "timestamp": 2,
        "requestId": "second",
        "tierOutcome": {"fastOutcome": "applied"},
        "attempts": [
            {"model": "gpt-6.2-sol", "status": 429},
            {"usage": usage | {"cacheReadInputTokens": 100_000, "cacheCreationInputTokens": 10_000}},
        ],
    }
    third = common | {"timestamp": 3, "requestId": "third", "usage": usage, "cacheProvenance": "synthesized"}

    async def told(*args):
        assert args[:3] == ("logs", "--conversation", "private thread")
        return {"logs": [third, second, second, first, first | {"requestedModel": "advisor"}]}

    proxy._told = told
    service = engine.Engine.__new__(engine.Engine)
    service._tasks = set()
    service._pricing_slots = asyncio.Semaphore(2)
    service.llm = SimpleNamespace(opencodex=proxy)
    service.store = store
    monkeypatch.setattr(engine, "SERVED_LOOKS", (0,))

    async def run():
        service._record_call(
            {
                "model": model,
                "task": "analysis",
                "state": "ok",
                "backend": "opencodex",
                "tokens": 450_036,
                "conversation": "private thread",
                "seconds": 2,
                "verbosity": "low",
                "reasoning_tokens": 15,
                "output_tokens": 36,
                "prompt_hash": metering.fingerprint("private question"),
                "attachments": True,
                "search": False,
            }
        )
        await asyncio.gather(*service._tasks)

    asyncio.run(run())
    stored = store.query("SELECT * FROM model_calls")[0]
    assert "private" not in str(stored) and "p123abc" not in str(stored)
    attempts = json.loads(stored["model_requests"])
    assert [row["request_index"] for row in attempts] == [0, 1, 1, 2]
    assert attempts[1]["status"] == 429
    usage_report = spending.report(store, 7, "UTC")
    stats = usage_report["cache"]
    assert (stats["observed"], stats["synthesized"], stats["unknown"]) == (2, 1, 1)
    assert stats["coverage"] == 0.5
    assert stats["read_rate"] == pytest.approx(1 / 3)
    assert stats["write_rate"] == pytest.approx(1 / 30)
    assert stats["first_read_rate"] == 0 and stats["followup_read_rate"] == pytest.approx(2 / 3)
    assert stats["first_output_ms"]["p50"] == 120
    assert stats["duration_ms"]["p90"] == 2000
    assert stats["reasoning_tokens"]["p95"] == 15
    assert stats["routes"][0] == {
        "provider": "vendor",
        "channel": "subscription",
        "model": "gpt-6.3-astra",
        "requests": 2,
        "tokens": 300_024,
        "fast": False,
    }
    assert stats == usage_report["models"][0]["cache"] == usage_report["tasks"][0]["cache"]
    assert usage_report["configurations"][0]["verbosity"] == "low"
    assert stats["input_cost"] == pytest.approx(
        (300_000 * 8 + 40_000 * 16 + 100_000 * 0.8 + 10_000 * 20) / 1e6
    )
    assert usage_report["totals"]["cost"] == pytest.approx(stats["input_cost"] + 48 * 40 / 1e6)


def test_older_ledger_reopens_and_unknown_decision_cache_is_never_counted_as_zero(tmp_path):
    path = tmp_path / "usage.sqlite3"
    old = Store(path)
    old.add_model_call(
        {
            "model": "combo/gpt-6.3-astra--fast",
            "backend": "opencodex",
            "task": "brief",
            "state": "ok",
            "input_tokens": 42,
            "output_tokens": 0,
            "tokens": 42,
            "cache_read_tokens": 0,
        }
    )
    old.execute("ALTER TABLE model_calls DROP COLUMN metering")
    old.execute("ALTER TABLE model_calls DROP COLUMN model_requests")
    old.close()
    store = Store(path)
    decision = Jev.__new__(Jev)
    decision._store = store
    sent = {"model": "liquid/d1.3-ultra", "state": "ok", "provider": "liquid"}
    sent.update(decision_usage("liquid", {"usage": {"input_tokens": 50}}))
    decision._spent(sent, "decision:screen", 0.23, {"test": {"type": "noul", "instructions": "private"}})
    assert store.scalar("SELECT cache_read_tokens FROM model_calls WHERE kind='decision'") is None
    assert len(store.model_call_totals("")) == 2
    report = spending.report(store, 7, "UTC")
    assert report["totals"]["unpriced_tokens"] == 42
    assert report["cache"]["read_tokens"] is None and report["cache"]["unknown"] == 2
    assert all(row["cache_read_tokens"] is None for row in report["tasks"])
    assert report["cache"]["first_read_rate"] is None
    assert report["cache"]["input_cost"] == pytest.approx(50 * 0.042 / 1e6)
    assert "private" not in str(report)
    store.close()


@pytest.mark.parametrize(
    ("retry", "proxy_usage"),
    [
        (False, {"input_tokens": 70, "cache_read_tokens": 30, "cache_write_tokens": 0}),
        (True, {"input_tokens": 70, "cache_read_tokens": 30, "cache_write_tokens": 0}),
        (True, {"input_tokens": 60, "cache_write_tokens": 40}),
        (True, {"input_tokens": 100, "cache_source": "synthesized"}),
        (False, {}),
        (True, {}),
    ],
)
def test_advisor_usage_survives_proxy_omissions_and_retries(retry, proxy_usage):
    store = Store(":memory:")
    usage = metering.openai_usage(
        {
            "input_tokens": 100,
            "output_tokens": 2,
            "input_tokens_details": {
                "cached_tokens": 30,
                "cache_write_tokens": 40,
                "cache_write_tokens_details": {"ttl_12h_tokens": 10},
            },
        }
    )
    call = store.add_model_call(
        usage
        | {
            "model": "combo/gpt-6.2-sol",
            "backend": "opencodex",
            "task": "analysis",
            "kind": "advisor",
            "state": "ok",
            "tokens": 102,
        }
    )
    attempts = [{"model": "gpt-6.2-sol", "status": 429}] if retry else []
    final = {"model": "gpt-6.3-astra", "status": 200, "request_index": 0}
    if proxy_usage:
        final.update({"output_tokens": 2, "tokens": 102, "cache_source": "observed"} | proxy_usage)
    store.set_model_requests(call, [*attempts, final])
    report = spending.report(store, 7, "UTC")
    assert report["cache"]["requests"] == 1 + int(retry)
    assert report["cache"]["unknown"] == int(retry)
    assert report["cache"]["first_read_rate"] == 0.3
    assert report["cache"]["write_30m_tokens"] == 30
    assert report["cache"]["write_12h_tokens"] == 10
    assert report["cache"]["input_cost"] == pytest.approx((30 * 8 + 30 * 0.4 + 30 * 10 + 10 * 20) / 1e6)
    assert report["totals"]["tokens"] == 102
    assert report["totals"]["unpriced_tokens"] == 0
    store.close()


@pytest.mark.parametrize(
    ("proxy_read", "proxy_write", "write", "long_write"),
    [(20, 0, 40, 10), (20, 25, 25, None), (80, 0, 0, None)],
)
def test_advisor_preserves_proxy_counts_and_billed_retries(proxy_read, proxy_write, write, long_write):
    store = Store(":memory:")
    usage = metering.openai_usage(
        {
            "input_tokens": 100,
            "output_tokens": 2,
            "input_tokens_details": {
                "cache_write_tokens": 40,
                "cache_write_tokens_details": {"ttl_12h_tokens": 10},
            },
        }
    )
    call = store.add_model_call(
        usage | {"model": "combo/test", "task": "analysis", "kind": "advisor", "state": "ok"}
    )
    store.set_model_requests(
        call,
        [
            {"model": "gpt-6.2-sol", "status": 502, "input_tokens": 7, "output_tokens": 1, "tokens": 8},
            {
                "model": "gpt-6.3-astra",
                "status": 200,
                "tokens": 102,
                "input_tokens": 100 - proxy_read - proxy_write,
                "output_tokens": 2,
                "cache_read_tokens": proxy_read,
                "cache_write_tokens": proxy_write,
                "cache_source": "observed",
            },
        ],
    )
    report = spending.report(store, 7, "UTC")
    assert report["cache"]["read_tokens"] == proxy_read
    assert report["cache"]["write_tokens"] == write
    assert report["cache"]["write_12h_tokens"] == long_write
    assert report["totals"]["tokens"] == 110
    assert report["totals"]["cost"] == pytest.approx(
        pricing.cost("gpt-6.2-sol", 7, 1, 0, 0)
        + pricing.cost(
            "gpt-6.3-astra", 100 - proxy_read - write, 2, proxy_read, write, write_12h=long_write or 0
        )
    )
    store.close()
