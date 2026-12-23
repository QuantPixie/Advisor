"""Capabilities of models reached through the Codex and Claude Code harnesses."""

import re
from typing import Any

EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Makers that give their models more than one name, and the two the blind review knows by theirs.
MAKERS = (
    ("openai", r"(chat)?gpt|codex|o\d"),
    ("anthropic", r"claude"),
    ("google", r"gemini|gemma"),
    ("meta", r"llama|muse"),
    ("mistral", r"[a-z]*[sx]tral"),
    ("moonshot", r"moonshot|kimi"),
    ("alibaba", r"qwen|qwq|qvq"),
)
SHORT_ANSWERS = {"triage", "gate", "reading", "brief", "advisor", "discussion"}


def family(model: str) -> str:
    """Normalize only for matching. Providers and the ledger need the actual route and tier."""
    return model.rsplit("/", 1)[-1].casefold().removesuffix("--fast").removesuffix("[1m]")


def maker(model: str) -> str:
    """Whose model it is, by its own name. The relay that serves it does not make it a second opinion."""
    name = re.sub(r"^([a-z]+\.)+", "", family(model))  # us.anthropic.claude-opus-5
    for owner, pattern in MAKERS:
        if re.match(pattern, name):
            return owner
    return re.match(r"[a-z]*", name)[0]


def answers_to(model: str) -> set[str]:
    """The names its answer may carry. The route or every prefix can be left out, and the speed suffix
    asks for a tier: it names no other model."""
    names = {model, model.removesuffix("--fast")}
    return names | {part for name in names for part in (name.split("/", 1)[-1], name.rsplit("/", 1)[-1])}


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


def output_room(answer: int, effort: str) -> int:
    """Reasoning is written into the same allowance as the answer, and a harder effort writes more."""
    return answer * {"high": 2, "xhigh": 4, "max": 4}.get(effort, 1)


def verbosity(task: str, model: str, harness: str) -> str:
    if harness != "codex" or not re.fullmatch(r"gpt-6(?:\.\d+)?-(astra|sol|luna|terra)", family(model)):
        return ""
    return "low" if task in SHORT_ANSWERS else "medium"
