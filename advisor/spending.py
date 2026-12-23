"""Usage history grouped by requested model and task, priced by actual request when available."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from . import pricing
from .cache_stats import CacheStats
from .metering import CONFIG, SPLIT, count
from .store import Store
from .util import iso, utcnow

RANGES = (1, 7, 30, 90)  # days the page can look back over; one day goes by the hour
STATES = ("failed", "timeout", "cancelled", "invalid")


def _buckets(days: int, zone: ZoneInfo) -> tuple[datetime, list[str], str]:
    """Where the range starts, every bucket in it in the reader's time, and their width."""
    now = utcnow().astimezone(zone)
    if days == 1:
        start = now.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
        return (
            start,
            [(start + timedelta(hours=step)).strftime("%Y-%m-%dT%H:00") for step in range(24)],
            "hour",
        )
    start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    # A day is taken off the calendar rather than added in hours, so a change of clocks cannot skip one.
    labels = [(start.date() + timedelta(days=step)).isoformat() for step in range(days)]
    return start, labels, "day"


def _blank() -> dict[str, Any]:
    return (
        {"kinds": [], "calls": 0, "errors": 0, "by_state": dict.fromkeys(STATES, 0)}
        | {"tokens": 0, "unreported": 0, "unpriced_tokens": 0, "cost": None, "last": ""}
        | dict.fromkeys(SPLIT, 0)
    )


def _decode(raw: str | None, expected: type) -> Any:
    if raw:
        try:
            value = json.loads(raw)
            if isinstance(value, expected):
                return value
        except ValueError:
            pass
    return expected()


def _write_ttl(row: dict, receipt: dict) -> None:
    if row["cache_write_tokens"] == receipt.get("cache_write_tokens"):
        for name in ("cache_write_30m_tokens", "cache_write_12h_tokens"):
            if row.get(name) is not None:
                receipt.setdefault(name, row[name])


def _advisor_receipt(row: dict, requests: list[dict]) -> None:
    """The advisor makes one Responses call. Its usage belongs to the final attempt only."""
    receipt = requests[-1]
    if (
        receipt.get("aggregate")
        or not 200 <= (receipt.get("status") or 200) < 300
        or any(200 <= (part.get("status") or 0) < 300 for part in requests[:-1])
        or row["input_tokens"] is None
        or row["output_tokens"] is None
        or row["tokens"] != sum(row[name] or 0 for name in SPLIT)
        or receipt.get("tokens", row["tokens"]) != row["tokens"]
        or receipt.get("output_tokens", row["output_tokens"]) != row["output_tokens"]
    ):
        return

    if "tokens" not in receipt:
        # A status-only log still identifies the model, provider and applied tier.
        receipt.update({name: row[name] for name in (*SPLIT, "tokens")})
        receipt["cache_source"] = row.get("cache_source", "unknown")
    elif row.get("cache_source") == "observed":
        # Some proxy schemas omit a counter or fill it with zero. Keep confirmed counts
        # for the other counter and partition the same input total exactly once.
        observed = receipt.get("cache_source") == "observed"
        read = receipt.get("cache_read_tokens") if observed else None
        write = receipt.get("cache_write_tokens") if observed else None
        if read is None:
            read = row["cache_read_tokens"]
        if not write and row["cache_write_tokens"] is not None:
            write = row["cache_write_tokens"]
        given = row["tokens"] - row["output_tokens"] - (read or 0) - (write or 0)
        if given < 0:
            return
        receipt.update(
            input_tokens=given, cache_read_tokens=read, cache_write_tokens=write, cache_source="observed"
        )
    _write_ttl(row, receipt)


def _requests(row: dict) -> list[dict]:
    """Prefer the actual attempts. Keep missing tokens unpriced if only part of a run is known."""
    requests = _decode(row["model_requests"], list)
    if not requests and row["routed"]:
        for model, split in _decode(row["routed"], dict).items():
            if isinstance(split, list) and len(split) == 4 and all(count(v) is not None for v in split):
                requests.append(
                    dict(zip(SPLIT, split, strict=True))
                    | {
                        "model": model.removesuffix("--fast"),
                        "fast": model.endswith("--fast"),
                        "tokens": sum(split),
                        "aggregate": True,
                    }
                )
    if requests and all(isinstance(part, dict) for part in requests):
        if row["kind"] == "advisor":
            _advisor_receipt(row, requests)
        elif len(requests) == 1:
            _write_ttl(row, requests[0])
        missing = (row["tokens"] or 0) - sum(part.get("tokens") or 0 for part in requests)
        if missing > 0:
            incomplete = [part for part in requests if "tokens" not in part]
            if len(incomplete) == 1:
                incomplete[0]["tokens"] = missing
            else:
                requests.append({"model": "", "tokens": missing})
        return requests

    # No receipt, or a legacy harness total. Its individual context lengths and positions are unknown.
    single = row["kind"] in ("advisor", "decision") or row["backend"] in ("openai", "anthropic")
    model = row.get("served_model", "")
    return [
        row
        | {
            "model": model,
            "aggregate": not single,
            "request_index": 0 if single else None,
            "tokens": row["tokens"] if row["tokens"] is not None else sum(row[key] or 0 for key in SPLIT),
        }
    ]


def _charges(part: dict, requested: str, kind: str) -> tuple[float | None, float | None, int]:
    """Full cost, input cost and unpriced tokens. Never infer applied Fast from a route name."""
    model = part.get("model") or requested
    if model == "openai/gpt-6-luna" and kind != "decision":
        model = "gpt-6-luna"
    tokens = part.get("tokens") or 0
    if (
        part.get("input_tokens") is None
        or part.get("output_tokens") is None
        or (requested.endswith("--fast") and part.get("fast") is None)
    ):
        return None, None, tokens
    if part.get("fast"):
        model = model.removesuffix("--fast") + "--fast"
    elif part.get("fast") is False:
        model = model.removesuffix("--fast")
    given, output, read, write = (part.get(key) or 0 for key in SPLIT)
    if given + output + read + write != tokens:
        return None, None, tokens
    params = {
        "write_12h": part.get("cache_write_12h_tokens") or 0,
        "write_1h": part.get("cache_write_1h_tokens") or 0,
        "aggregate": part.get("aggregate", False),
    }
    cost = pricing.cost(model, given, output, read, write, **params)
    if cost is None:
        return None, None, tokens
    inputs = pricing.cost(model, given, 0, read, write, **params) if output else cost
    return cost, inputs, 0


def _usage() -> dict[str, Any]:
    return {"calls": 0, "tokens": 0, "cost": None, "unreported": 0, "unpriced_tokens": 0}


def _add(total: dict, usage: dict) -> None:
    for key in ("calls", "tokens", "unreported", "unpriced_tokens"):
        total[key] += usage[key]
    if usage["cost"] is not None:
        total["cost"] = (total["cost"] or 0) + usage["cost"]


def _priced(row: dict, *, budget: bool = False) -> dict:
    """Count a logical call once, pricing each physical receipt exactly as in the chart."""
    row.update(_decode(row["metering"], dict))
    result = _usage()
    result["calls"] = 1
    for part in _requests(row):
        cost, _, unknown = _charges(part, row["model"], row["kind"])
        if cost is not None:
            result["cost"] = (result["cost"] or 0) + cost
        elif budget:
            result["unpriced_calls"] = 1
        result["tokens"] += part.get("tokens") or 0
        result["unpriced_tokens"] += unknown
    result["unreported"] = int(row["tokens"] is None and not result["tokens"])
    return result


def budget_usage(store: Store, start: datetime) -> dict:
    result = _usage()
    result["unpriced_calls"] = 0
    until = iso(start + timedelta(days=1))
    for row in store.model_receipts(iso(start)):
        if row["state"] != "invalid" and row["at"] < until:
            usage = _priced(row, budget=True)
            _add(result, usage)
            result["unpriced_calls"] += usage.get("unpriced_calls", 0)
    return result


def job_usage(store: Store, job_id: str) -> dict | None:
    """A job may straddle a chart boundary. Count all its retained receipts, including retries."""
    attempts: dict[int, dict] = defaultdict(_usage)
    total = _usage()
    for row in store.job_receipts(job_id):
        usage = _priced(row)
        _add(total, usage)
        _add(attempts[row["number"]], usage)
    if not attempts:
        return None
    last = store.last_attempt_number(job_id)
    return {
        "total": total,
        "last": attempts.get(last) if last is not None else None,
        "number": last,
        "attempts": [dict(number=n, **entry) for n, entry in attempts.items()],
    }


def report(store: Store, days: int, timezone: str, labels: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The page's figures over ``days``; ``labels`` names each task in the reader's language."""
    days = days if days in RANGES else 30
    labels = labels or {}
    try:
        zone = ZoneInfo(timezone)
    except (KeyError, ValueError):
        zone = ZoneInfo("America/New_York")
    start, buckets, width = _buckets(days, zone)
    since = iso(start)
    series: dict[str, dict[str, dict[str, Any]]] = {label: {"models": {}, "tasks": {}} for label in buckets}
    models: dict[str, dict[str, Any]] = {}
    tasks: dict[str, dict[str, Any]] = {}

    def bucket(hour: str) -> str:
        moment = datetime.strptime(hour, "%Y-%m-%dT%H").replace(tzinfo=UTC).astimezone(zone)
        return moment.strftime("%Y-%m-%dT%H:00") if width == "hour" else moment.date().isoformat()

    def point(label: str, group: str, key: str) -> dict[str, Any] | None:
        if label not in series:
            return None
        return series[label][group].setdefault(key, {"cost": 0.0, "tokens": 0, "calls": 0, "errors": 0})

    cache = CacheStats()
    by_config: dict[tuple, CacheStats] = defaultdict(CacheStats)
    groups: dict[tuple, dict] = defaultdict(_usage)
    recent: dict[str, dict] = {}
    unlinked = _usage()
    local_labels: dict[str, str] = {}
    for row in store.model_receipts(since):
        row.update(_decode(row["metering"], dict))
        hour = row["at"][:13]
        if hour not in local_labels:
            local_labels[hour] = bucket(hour)
        label = local_labels[hour]
        model, task = row["model"], row["task"]
        calls = int(row["state"] != "invalid")
        errors = int(row["state"] != "ok")
        if model not in models:
            models[model] = {"model": model, "tasks": [], "served": {}, "cache": CacheStats()} | _blank()
        if task not in tasks:
            tasks[task] = {
                "task": task,
                "label": labels.get(task, task),
                "models": [],
                "cache": CacheStats(),
            } | _blank()
        by_model, by_task = models[model], tasks[task]
        cost, tokens, unpriced = None, 0, 0
        amounts = dict.fromkeys(SPLIT, 0)
        if calls:
            attempts = _requests(row)
            config = by_config[tuple(row.get(field) for field in CONFIG)]
            summaries = (cache, by_model["cache"], by_task["cache"], config)
            for stats in summaries:
                stats.call(row, attempts)
            for part in attempts:
                spent, inputs, unknown = _charges(part, model, row["kind"])
                if spent is not None:
                    cost = (cost or 0) + spent
                unpriced += unknown
                tokens += part.get("tokens") or 0
                for name in SPLIT:
                    amounts[name] += part.get(name) or 0
                if part.get("model") and (row["model_requests"] or row["routed"] or row.get("served_model")):
                    served = by_model["served"]
                    name = part["model"] + ("--fast" if part.get("fast") else "")
                    served[name] = served.get(name, 0) + (part.get("tokens") or 0)
                for stats in summaries:
                    stats.request(part, inputs)
            usage = {
                "calls": 1,
                "cost": cost,
                "tokens": tokens,
                "unpriced_tokens": unpriced,
                "unreported": int(row["tokens"] is None and not tokens),
            }
            if row["job_state"] and row["number"]:
                key = row["trigger"], row["job_state"]
                _add(groups[key], usage)
                if row["job_id"] not in recent:
                    groups[key]["jobs"] = groups[key].get("jobs", 0) + 1
                    recent[row["job_id"]] = {
                        k: row[k] for k in ("symbol", "trigger", "job_state", "queued_at")
                    }
            else:
                _add(unlinked, usage)
        for group, key, entry, others, other in (
            ("models", model, by_model, "tasks", task),
            ("tasks", task, by_task, "models", model),
        ):
            if row["kind"] not in entry["kinds"]:
                entry["kinds"].append(row["kind"])
            if other not in entry[others]:
                entry[others].append(other)
            entry["calls"] += calls
            entry["errors"] += errors
            if row["state"] in STATES:
                entry["by_state"][row["state"]] += 1
            entry["tokens"] += tokens
            entry["unreported"] += int(calls and row["tokens"] is None and not tokens)
            for name in SPLIT:
                entry[name] += amounts[name]
            entry["unpriced_tokens"] += unpriced
            if cost is not None:
                entry["cost"] = (entry["cost"] or 0.0) + cost
            entry["last"] = max(entry["last"], row["at"])
            if (spot := point(label, group, key)) is not None:
                spot["cost"] += cost or 0.0
                spot["tokens"] += tokens
                spot["calls"] += calls
                spot["errors"] += errors

    def ranked(entries: dict[str, dict[str, Any]], key: str) -> list[dict[str, Any]]:
        return sorted(
            entries.values(), key=lambda entry: (-(entry["cost"] or 0.0), -entry["tokens"], entry[key])
        )

    listed_models, listed_tasks = ranked(models, "model"), ranked(tasks, "task")
    model_errors, task_errors = store.model_call_errors(since), store.model_call_errors(since, by="task")
    for entry in listed_models:
        found = pricing.rates(entry["model"])
        entry["rates"] = found._asdict() if found else None
        entry["recent_errors"] = model_errors.get(entry["model"], [])
    for entry in listed_tasks:
        entry["recent_errors"] = task_errors.get(entry["task"], [])
    for entry in listed_models + listed_tasks:
        entry["cache"] = entry["cache"].summary()
        for name in ("read", "write"):
            field = f"cache_{name}_tokens"
            # Older positive counts can still be shown, even without provenance for a rate.
            if not entry[field] and entry["cache"][f"{name}_tokens"] is None:
                entry[field] = None
    configurations = []
    for key, stats in sorted(by_config.items(), key=lambda pair: -pair[1].requests):
        fields = dict(zip(CONFIG, key, strict=True))
        fields["label"] = labels.get(fields["task"], fields["task"])
        configurations.append(fields | {"cache": stats.summary()})
    return {
        "analyses": {
            "groups": [
                dict(trigger=trigger, state=state, **usage) for (trigger, state), usage in groups.items()
            ],
            "unlinked": unlinked,
            "recent": [
                job | {"usage": job_usage(store, job_id)}
                for job_id, job in sorted(
                    recent.items(), key=lambda item: item[1]["queued_at"], reverse=True
                )[:20]
            ],
        },
        "days": days,
        "cache": cache.summary(),
        "configurations": configurations,
        "ranges": list(RANGES),
        "bucket": width,
        "timezone": zone.key,
        "since": since,
        "recording_since": store.scalar("SELECT MIN(at) FROM model_calls"),
        "models": listed_models,
        "tasks": listed_tasks,
        "series": [{"at": label} | series[label] for label in buckets],
        "totals": {
            "cost": sum(entry["cost"] or 0.0 for entry in listed_models),
            "tokens": sum(entry["tokens"] for entry in listed_models),
            "calls": sum(entry["calls"] for entry in listed_models),
            "errors": sum(entry["errors"] for entry in listed_models),
            "unpriced_tokens": sum(entry["unpriced_tokens"] for entry in listed_models),
        },
    }
