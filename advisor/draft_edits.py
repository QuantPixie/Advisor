"""Correct a reviewed draft in place: only the text fields a finding is about, nothing else.

Rewriting a whole part to answer one finding writes new sentences everywhere, and the next review
finds something in them; the corrections never run out. A text edit replaces the one field named and
leaves every other byte as it was, so the next review has only that field to look at again
(``changed_paths``). Prices, steps, keys, choices and numbers are never edited this way: what needs
one of those changed is rewritten as a part, as before.
"""

from __future__ import annotations

import copy
from typing import Any, Literal

from pydantic import BaseModel, Field

Part = Literal["judgment", "plan", "horizon"]
# Free-text fields that are nevertheless not prose: an identifier, a date, a verbatim quotation,
# a contract or a link. Never edited as text.
NOT_PROSE = frozenset({"id", "key", "at", "url", "quote", "expiry", "stock_replacement", "source"})
CHANGED_LIMIT = 40  # past this many changed fields in one part, the part is named instead


class TextEdit(BaseModel):
    path: str = Field(
        description=(
            "The path in the draft of the text field to change, with dots and indexes counted from 0, for "
            "example summary, action.holders or plan.events.1.outcomes.0.then"
        )
    )
    text: str = Field(min_length=1, description="The complete corrected text of this field")


class DraftEdits(BaseModel):
    edits: list[TextEdit] = Field(
        description=(
            "For problems that rewording alone can solve, the corrected text field by field. Change only "
            "the fields the problem is in, and leave every other word as it is"
        )
    )
    rewrite: list[Part] = Field(
        description=(
            "The parts in which a price level, a percentage, a step, an outcome, a choice or anything else "
            "that is not text also has to change. Do not list a part where changing the text is enough"
        )
    )


def _steps(path: str) -> list[str | int]:
    return [int(p) if p.isdigit() else p for p in path.split(".") if p != ""]


def _resolve(schema: dict[str, Any]) -> list[dict[str, Any]]:
    return [schema, *schema.get("anyOf", []), *schema.get("oneOf", [])]


def editable(schema: dict[str, Any], path: str) -> bool:
    """Whether ``path`` names a prose field of ``schema`` (a strict JSON schema): a string with no
    fixed set of values, not one of ``NOT_PROSE``."""
    node, last = schema, None
    for step in _steps(path):
        found = None
        for option in _resolve(node):
            if isinstance(step, int) and option.get("type") == "array" and "items" in option:
                found = option["items"]
            elif isinstance(step, str) and step in option.get("properties", {}):
                found = option["properties"][step]
            if found is not None:
                break
        if found is None:
            return False
        node, last = found, step
    if not isinstance(last, str) or last in NOT_PROSE:
        return False
    return any(o.get("type") == "string" and "enum" not in o and "const" not in o for o in _resolve(node))


def apply_edits(
    draft: dict[str, Any], edits: list[TextEdit], schema: dict[str, Any], *, skip: set[str] = frozenset()
) -> tuple[dict[str, Any], list[str], list[str]]:
    """``draft`` with each edit applied where it names an existing prose field outside the parts
    ``skip`` (top-level names), the paths applied, and those refused."""
    changed, applied, refused = copy.deepcopy(draft), [], []
    for edit in edits:
        steps = _steps(edit.path)
        if not steps or steps[0] in skip or not editable(schema, edit.path):
            refused.append(edit.path)
            continue
        holder: Any = changed
        try:
            for step in steps[:-1]:
                holder = holder[step]
            if not isinstance(holder[steps[-1]], str):
                raise TypeError
        except (KeyError, IndexError, TypeError):
            refused.append(edit.path)
            continue
        holder[steps[-1]] = edit.text
        applied.append(edit.path)
    return changed, applied, refused


def changed_paths(before: Any, after: Any, prefix: str = "") -> list[str]:
    """The fields that differ between two drafts, as paths; a list whose length changed is named whole,
    and a part with more than ``CHANGED_LIMIT`` changes is named instead of them."""
    if isinstance(before, dict) and isinstance(after, dict):
        found: list[str] = []
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in before or key not in after:
                found.append(path)
                continue
            inner = changed_paths(before[key], after[key], path)
            found.extend([path] if not prefix and len(inner) > CHANGED_LIMIT else inner)
        return found
    if isinstance(before, list) and isinstance(after, list):
        if len(before) != len(after):
            return [prefix]
        return [
            p
            for i, (b, a) in enumerate(zip(before, after, strict=True))
            for p in changed_paths(b, a, f"{prefix}.{i}")
        ]
    return [] if before == after else [prefix]
