"""Capabilities of models reached through the Codex and Claude Code harnesses."""

import re
from typing import Any

EFFORTS = ("low", "medium", "high", "xhigh", "max")
SHORT_ANSWERS = {"triage", "gate", "reading", "brief", "advisor", "discussion"}


def family(model: str) -> str:
    """Normalize only for matching. Providers and the ledger need the actual route and tier."""
    return model.rsplit("/", 1)[-1].casefold().removesuffix("--fast").removesuffix("[1m]")


def providers(model: str, rows: list[dict[str, Any]]) -> set[str]:
    """Failure domains for a route, including every leg of a combo. Unknown is never independent."""
    index = {row["id"]: row for row in rows}
    name = model.removesuffix("--fast")
    row = index.get(name) or index.get(model) or {}
    route = row.get("route")
    if not route:
        if name.startswith("combo/") or name == "jev-auto":
            return set()
        route = [{"id": name}]
    targets = row.get("target_providers", [])
    result = set()
    for i, step in enumerate(route):
        key = step["id"]
        prefix, sep, _ = key.partition("/")
        owner = prefix if sep else index.get(key, {}).get("provider", "")
        provider = (targets[i] if i < len(targets) else owner).casefold().removesuffix("-apikey")
        if provider in ("", "system", "combo", "unknown"):
            return set()
        result.add(provider)
        # A relay's name alone does not make two models from the same vendor independent.
        if family(key).startswith("gpt-"):
            result.add("openai")
        elif family(key).startswith("claude-"):
            result.add("anthropic")
    return result


def efforts(model: str, harness: str = "codex") -> tuple[str, ...]:
    name = family(model)
    if harness == "codex" and name in {"gpt-6-luna", "gpt-6.0-luna"}:
        return ("none", *EFFORTS)
    if re.match(r"claude-(opus|sonnet)-4-6\b", name):
        return ("low", "medium", "high", "max")
    return EFFORTS


def supported_effort(model: str, harness: str, requested: str) -> str:
    """An existing preference can outlive its model, chain or harness."""
    allowed = efforts(model, harness)
    if not requested or requested in allowed:
        return requested
    if requested == "xhigh":
        return "high"
    return "low" if requested == "none" else "medium"


def verbosity(task: str, model: str, harness: str) -> str:
    if harness != "codex" or not re.fullmatch(r"gpt-6(?:\.\d+)?-(astra|sol|luna|terra)", family(model)):
        return ""
    return "low" if task in SHORT_ANSWERS else "medium"
