"""Normalize vendor usage without filling in missing observations or recording request content."""

from __future__ import annotations

import hashlib
import json
import math
import re
from contextvars import ContextVar
from typing import Any

# A page may be read concurrently for different questions. The ledger gets only the prefix
# digest, never the URL, page or question. It is a sample identifier, not a configuration.
page_hash: ContextVar[str | None] = ContextVar("page_hash", default=None)

SPLIT = ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
HASHES = ("prompt_hash", "tools_hash", "schema_hash")
CONFIG = (
    "task",
    "model",
    "backend",
    "kind",
    "effort",
    *HASHES,
    "attachments",
    "search",
    "verbosity",
    "fallback",
)


def fingerprint(value: Any) -> str:
    """Keep the order sent to the model, including ordered tool definitions and schema properties."""
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8", errors="replace")).hexdigest()[:16]


def count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def _object(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def identifier(value: Any) -> str:
    """A model/provider identifier, never a pool member's account label."""
    if not isinstance(value, str) or not re.fullmatch(r"[\w./:+-]{1,160}", value, re.ASCII):
        return ""
    return re.sub(r"-[pok][0-9a-f]{6}(?=/|$)", "", value)


def millis(value: Any) -> float | None:
    if type(value) in (int, float) and 0 <= value < 2**63 and math.isfinite(value):
        return value
    return None


def metadata(row: dict) -> dict[str, Any]:
    """Allowlist receipt data. Do not serialize the caller's working dictionary or thread id."""
    kept = {}
    for key in (*HASHES, "page_hash"):
        value = row.get(key)
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{16}", value):
            kept[key] = value
    for key in ("search", "attachments", "fast"):
        if isinstance(row.get(key), bool):
            kept[key] = row[key]
    for key in ("served_model", "provider", "channel", "verbosity", "fallback"):
        if value := identifier(row.get(key)):
            kept[key] = value
    if row.get("backend") in ("anthropic", "openai"):
        kept.setdefault("channel", "api")
        if row["backend"] == "anthropic":
            kept.setdefault("provider", "anthropic")
    for key in (
        "reasoning_tokens",
        "cache_write_30m_tokens",
        "cache_write_12h_tokens",
        "cache_write_1h_tokens",
    ):
        if count(row.get(key)) is not None:
            kept[key] = row[key]
    if millis(row.get("first_output_ms")) is not None:
        kept["first_output_ms"] = row["first_output_ms"]
    read, write = count(row.get("cache_read_tokens")), count(row.get("cache_write_tokens"))
    source = row.get("cache_source")
    if read is not None or write is not None:
        if row.get("backend") == "opencodex" and not read and not write:
            source = "synthesized"
        elif source is None and (read or write or row.get("backend") == "anthropic"):
            source = "observed"
    if source in ("observed", "synthesized"):
        kept["cache_source"] = source
    return kept


def model_aggregates(rows: Any) -> list[dict[str, Any]]:
    """A harness may report per-model totals without individual request receipts."""
    if not isinstance(rows, list):
        return []
    aggregates = []
    for row in rows:
        if not isinstance(row, dict) or not (model := identifier(row.get("model"))):
            continue
        part = metadata(row)
        part.update(model=model.removesuffix("--fast"), aggregate=True)
        for key in SPLIT:
            if count(row.get(key)) is not None:
                part[key] = row[key]
        tokens = count(row.get("tokens"))
        if tokens is None and "input_tokens" in part and "output_tokens" in part:
            tokens = count(sum(part.get(key, 0) for key in SPLIT))
        # spending._requests reconciles a missing total with the rest of the call.
        if tokens is not None:
            part["tokens"] = tokens
        if tokens is not None or any(key in part for key in SPLIT):
            aggregates.append(part)
    return aggregates


def openai_usage(usage: dict, *, chat: bool = False) -> dict[str, Any]:
    """Responses, Chat Completions or Decisions. Reads and writes are disjoint parts of input."""
    usage = _object(usage)
    given = "prompt_tokens" if chat else "input_tokens"
    answer = "completion_tokens" if chat else "output_tokens"
    total, output = count(usage.get(given)), count(usage.get(answer))
    tokens = count(usage.get("total_tokens"))
    if tokens is None and total is not None and output is not None:
        tokens = count(total + output)
    details = _object(usage.get(f"{given}_details"))
    reasoning = count(_object(usage.get(f"{answer}_details")).get("reasoning_tokens"))
    read, write = count(details.get("cached_tokens")), count(details.get("cache_write_tokens"))
    ttl = _object(details.get("cache_write_tokens_details"))
    short, long = count(ttl.get("ttl_30m_tokens")), count(ttl.get("ttl_12h_tokens"))
    if short is not None and long is not None and write is None:
        write = short + long
    if write is not None and (short is not None or long is not None):
        if short is None and long <= write:
            short = write - long
        if long is None and short <= write:
            long = write - short
    if short is None or long is None or short + long != write:
        short = long = None
    if total is None or (read or 0) + (write or 0) > total:
        read = write = short = long = None
    return {
        "tokens": tokens,
        "input_tokens": total - (read or 0) - (write or 0) if total is not None else None,
        "output_tokens": output,
        "reasoning_tokens": reasoning if output is not None and (reasoning or 0) <= output else None,
        "cache_read_tokens": read,
        "cache_write_tokens": write,
        "cache_write_30m_tokens": short,
        "cache_write_12h_tokens": long,
        "cache_source": "observed" if read is not None or write is not None else "unknown",
    }
