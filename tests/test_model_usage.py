"""Every model call is put on the record with its tokens, and the Models page adds it up by model."""

import asyncio

import pytest

from advisor import codexrun, pricing, spending
from advisor import llm as models
from advisor.llm import Job, LLMTimeout
from advisor.opencodex import Opencodex, _attempts
from advisor.store import Store


def recorded(store: Store) -> list[dict]:
    return store.query("SELECT * FROM model_calls ORDER BY id")


def test_anthropic_56_list_prices_and_only_documented_priority_tiers():
    assert pricing.rates("anthropic/claude-opus-5-6") == pricing.Rates(4, 20, 0.2, 5)
    assert pricing.rates("anthropic/claude-opus-5-6--fast") == pricing.Rates(8, 40, 0.4, 10)
    assert pricing.rates("anthropic/claude-sonnet-5-6") == pricing.Rates(2, 10, 0.1, 2.5)
    assert pricing.rates("anthropic/claude-sonnet-5-6--fast") is None


def test_subscription_pool_receipts_hide_account_labels_and_preserve_api_billing():
    billing = {"anthropic": "subscription", "anthropic-apikey": "consent"}
    entry = {
        "attempts": [
            {"provider": owner, "model": "claude-opus-5-6"}
            for owner in ("anthropic-pabc123", "anthropic-apikey-p123abc", "anthropic-proxy")
        ]
    }
    rows = _attempts(entry, 0, billing)
    assert [(row["provider"], row["channel"]) for row in rows] == [
        ("anthropic", "subscription"),
        ("anthropic-apikey", "metered"),
        ("anthropic-proxy", ""),
    ]


def test_an_advisor_is_a_call_of_its_own_model_and_is_taken_out_of_the_run():
    store = Store(":memory:")
    ran = codexrun.Ran(
        '{"ok": true}',
        [],
        {"input_tokens": 100, "output_tokens": 50, "cache_read_tokens": 1000, "cache_write_tokens": 0},
        "completed",
        advice=(
            {
                "advisor": "A",
                "model": "combo/gpt-6.2-astra--fast",
                "question": "q",
                "opinion": "yes",
                "usage": {"input_tokens": 30, "output_tokens": 20, "cache_read_tokens": 0},
            },
        ),
    )
    token = models._ledger.set(store.add_model_call)
    try:
        with models._model_call(Job("analysis", "combo/claude-opus-5-5", "high", False), "opencodex"):
            models._codex_reply(ran, "combo/claude-opus-5-5")
    finally:
        models._ledger.reset(token)
    run, advisor = recorded(store)
    assert (run["model"], run["kind"], run["state"]) == ("combo/claude-opus-5-5", "call", "ok")
    assert (run["input_tokens"], run["output_tokens"], run["cache_read_tokens"], run["tokens"]) == (
        100,
        50,
        1000,
        1150,
    )
    assert (advisor["model"], advisor["kind"], advisor["input_tokens"], advisor["tokens"]) == (
        "combo/gpt-6.2-astra--fast",
        "advisor",
        30,
        50,
    )
    # The priority tier costs twice the list price where the vendor says so.
    assert pricing.cost(advisor["model"], 30, 20, 0, 0) == pytest.approx((30 * 16 + 20 * 80) / 1e6)


def test_a_failed_call_keeps_what_it_used_and_a_malformed_answer_is_an_error_but_not_a_call():
    store = Store(":memory:")
    token = models._ledger.set(store.add_model_call)
    try:
        with (
            pytest.raises(LLMTimeout),
            models._model_call(Job("triage", "combo/gpt-6.2-sol", "medium", False), "opencodex") as fields,
        ):
            fields.update(input_tokens=1_000_000, output_tokens=0, cache_read_tokens=0, cache_write_tokens=0)
            raise LLMTimeout("too slow")
    finally:
        models._ledger.reset(token)
    store.add_model_call({"task": "triage", "model": "combo/gpt-6.2-sol", "state": "invalid", "error": "x"})
    store.add_model_call({"task": "gate", "model": "jev-auto", "state": "ok", "tokens": 500})
    usage = spending.report(store, 7, "America/New_York")
    sol, auto = usage["models"]
    assert (
        sol["model"],
        sol["calls"],
        sol["errors"],
        sol["by_state"]["timeout"],
        sol["by_state"]["invalid"],
    ) == (
        "combo/gpt-6.2-sol",
        1,
        2,
        1,
        1,
    )
    assert sol["cost"] == pytest.approx(2.0)  # a million fresh input tokens at $2
    assert (auto["cost"], auto["unpriced_tokens"]) == (None, 500)
    assert usage["totals"] == {
        "cost": pytest.approx(2.0),
        "tokens": 1_000_500,
        "calls": 2,
        "errors": 2,
        "unpriced_tokens": 500,
    }
    today = usage["series"][-1]["models"]
    assert today["combo/gpt-6.2-sol"]["cost"] == pytest.approx(2.0)
    assert len(usage["series"]) == 7 and usage["bucket"] == "day"


def test_what_opencodex_served_a_run_with_is_read_from_its_log():
    log = {
        "logs": [
            {  # a request of the run: two attempts, the first failed after reading some input
                "requestedModel": "jev-auto",
                "attempts": [
                    {"model": "gpt-6.2-astra", "usage": {"inputTokens": 100, "outputTokens": 0}},
                    {
                        "model": "claude-opus-5-5",
                        "usage": {
                            "inputTokens": 1000,
                            "outputTokens": 50,
                            "cacheReadInputTokens": 600,
                            "cacheCreationInputTokens": 100,
                        },
                    },
                ],
            },
            {  # asked for the fast tier and given it
                "requestedModel": "jev-auto",
                "attempts": [
                    {
                        "model": "gpt-6.2-sol",
                        "usage": {"inputTokens": 10, "outputTokens": 5},
                        "tierOutcome": {"fastOutcome": "applied"},
                    }
                ],
            },
            {"requestedModel": "combo/gpt-6.2-astra--fast", "servedModel": "gpt-6.2-astra"},  # an advisor
        ]
    }
    proxy = Opencodex.__new__(Opencodex)

    async def told(*arguments):
        assert arguments[:3] == ("logs", "--conversation", "thread-1")
        return log

    proxy._told = told
    served = asyncio.run(proxy.served("thread-1", "jev-auto"))
    # opencodex counts the cached input in its input: what was not cached is what is left.
    assert served == {
        "gpt-6.2-astra": [100, 0, 0, 0],
        "claude-opus-5-5": [300, 50, 600, 100],
        "gpt-6.2-sol--fast": [10, 5, 0, 0],
    }


def test_a_run_is_priced_by_what_served_it_and_added_up_by_task():
    store = Store(":memory:")
    split = {"input_tokens": 300, "output_tokens": 50, "cache_read_tokens": 600, "cache_write_tokens": 100}
    automatic = store.add_model_call(
        {"task": "analysis", "backend": "opencodex", "model": "jev-auto", "state": "ok", "tokens": 1050}
        | split
    )
    store.set_model_call_routed(automatic, {"claude-opus-5-5": [300, 50, 600, 100]})
    # Asked for the fast tier, which opencodex did not apply: the list price, not twice it.
    fast = store.add_model_call(
        {"task": "brief", "backend": "opencodex", "model": "combo/claude-opus-5-5--fast", "state": "ok"}
        | {"tokens": 1050}
        | split
    )
    store.set_model_call_routed(fast, {"claude-opus-5-5": [300, 50, 600, 100]})
    store.add_model_call(
        {"task": "decision:screen", "backend": "decision", "model": "liquid/d1.3-ultra", "kind": "decision"}
        | {"state": "ok", "tokens": 1000, "input_tokens": 1000, "output_tokens": 0}
    )
    report = spending.report(store, 7, "America/New_York", {"analysis": "深度研判"})
    opus = pricing.cost("claude-opus-5-5", 300, 50, 600, 100)
    by_model = {row["model"]: row for row in report["models"]}
    assert by_model["jev-auto"]["cost"] == pytest.approx(opus)
    assert by_model["jev-auto"]["unpriced_tokens"] == 0
    assert by_model["jev-auto"]["served"] == {"claude-opus-5-5": 1050}
    assert by_model["combo/claude-opus-5-5--fast"]["cost"] == pytest.approx(opus)
    assert by_model["liquid/d1.3-ultra"]["cost"] == pytest.approx(1000 * 0.042 / 1e6)
    by_task = {row["task"]: row for row in report["tasks"]}
    assert (by_task["analysis"]["label"], by_task["analysis"]["models"]) == ("深度研判", ["jev-auto"])
    assert by_task["analysis"]["cost"] == pytest.approx(opus)
    assert by_task["decision:screen"]["label"] == "decision:screen"  # a task with no name keeps its key
    assert report["totals"]["cost"] == pytest.approx(2 * opus + 1000 * 0.042 / 1e6)
    assert report["totals"]["unpriced_tokens"] == 0
    assert sum(
        point["tasks"].get("analysis", {}).get("cost", 0) for point in report["series"]
    ) == pytest.approx(opus)
