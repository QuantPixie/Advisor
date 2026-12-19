"""How each decision-model provider is reached: its endpoint, the request it takes, the answers it gives.

A decision model answers questions that have a fixed set of answers (yes or no, one of several options,
a level on a scale) with the probability of each, in a fraction of a second and without writing text.
Inside the service every question is written the System One way (``choice`` / ``noul`` / ``score`` with
their ``criteria``), which TypeSafe and Liquid take as it is; OpenAI's Decisions API asks the same thing
under other names, and its answers are mapped back here. Pure functions only, so that the client
(``jev.py``), the tests and the benchmark all use one mapping.
"""

from __future__ import annotations

import math
from typing import Any, NamedTuple

from .metering import openai_usage


class Provider(NamedTuple):
    key: str
    label: str
    wire: str  # "systemone" or "openai"
    endpoint: str
    models: tuple[str, ...]  # the first is the default
    env: str  # the environment variable a key may come from
    key_url: str  # where the reader gets a key
    docs: str
    prices: dict[str, float | None]  # USD per million input tokens; output is free with all three


PROVIDERS: dict[str, Provider] = {
    "typesafe": Provider(
        "typesafe",
        "TypeSafe Jev",
        "systemone",
        "https://api.typesafe.ai/v1/systemone",
        ("jev-latest",),
        "TYPESAFE_API_KEY",
        "https://typesafe-ai.com",
        "https://docs.typesafe.ai/api/system-one",
        {"jev-latest": 0.042},
    ),
    "openai": Provider(
        "openai",
        "OpenAI",
        "openai",
        "https://api.openai.com/v1/decisions",
        ("gpt-6-luna",),
        "OPENAI_API_KEY",
        "https://platform.openai.com/api-keys",
        "https://developers.openai.com/api/docs/guides/decisions",
        {"gpt-6-luna": 0.10},
    ),
    "liquid": Provider(
        "liquid",
        "Liquid",
        "systemone",
        "https://api.liquid.ai/decisions/v1/systemone",
        ("d1.3-ultra", "d1.2-ultra", "d1.2"),
        "LIQUID_API_KEY",
        "https://console.liquid.ai/dashboard/api-keys",
        "https://docs.liquid.ai/api/guides/decisions",
        # d1.3-ultra is not on Liquid's own price page yet; this is the price OpenRouter and Artificial
        # Analysis list for it, the same as the d1.2-ultra Liquid publishes.
        {"d1.3-ultra": 0.042, "d1.2-ultra": 0.042, "d1.2": 0.02},
    ),
}
DEFAULT_PROVIDER = "typesafe"
MAX_OPTIONS = 16  # System One's limit; OpenAI takes more, but one question must mean the same everywhere


class Choice(NamedTuple):
    choice: str
    probability: float
    confidence: float
    probabilities: dict[str, float]


class Level(NamedTuple):
    score: float
    confidence: float


Answer = Choice | Level | float


def model_id(provider: str, model: str) -> str:
    """How a model is named in the records and the calibration tables: ``openai/gpt-6-luna``."""
    return f"{provider}/{model}"


def known(provider: Any, model: Any) -> bool:
    return isinstance(provider, str) and provider in PROVIDERS and model in PROVIDERS[provider].models


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def valid_question(question: Any) -> bool:
    if not isinstance(question, dict) or not _text(question.get("instructions")):
        return False
    kind = question.get("type")
    if kind == "noul":
        return question.keys() == {"type", "instructions"}
    if question.keys() != {"type", "instructions", "criteria"}:
        return False
    criteria = question["criteria"]
    if kind == "choice":
        return (
            isinstance(criteria, dict)
            and 2 <= len(criteria) <= MAX_OPTIONS
            and all(_text(name) and _text(description) for name, description in criteria.items())
        )
    return (
        kind == "score"
        and isinstance(criteria, list)
        and 2 <= len(criteria) <= 10
        and all(_text(level) for level in criteria)
    )


def valid_questions(questions: Any) -> bool:
    return (
        isinstance(questions, dict)
        and bool(questions)
        and all(_text(name) and valid_question(question) for name, question in questions.items())
    )


def request(provider: str, model: str, state: dict | str, questions: dict[str, dict]) -> dict[str, Any]:
    """The JSON body for one request; the questions are already checked with ``valid_questions``."""
    if PROVIDERS[provider].wire == "systemone":
        return {"model": model, "state": state, "questions": questions}
    evidence: Any = (
        state
        if isinstance(state, str)
        else [{"role": "user", "content": [{"type": "input_json", "data": state}]}]
    )
    asked = []
    for name, question in questions.items():
        kind = question["type"]
        if kind == "noul":
            asked.append({"type": "predicate", "name": name, "instructions": question["instructions"]})
        elif kind == "choice":
            choices = [{"value": value, "description": text} for value, text in question["criteria"].items()]
            asked.append(
                {"type": "choice", "name": name, "instructions": question["instructions"], "choices": choices}
            )
        else:
            levels = [{"label": level} for level in question["criteria"]]
            asked.append(
                {"type": "score", "name": name, "instructions": question["instructions"], "levels": levels}
            )
    return {"model": model, "input": evidence, "questions": asked}


def _number(value: Any, upper: float = 1) -> bool:
    return type(value) in (int, float) and 0 <= value <= upper


def _distribution(value: Any, expected: dict | list, tolerance: float) -> dict[str, float] | None:
    names = list(expected.keys()) if isinstance(expected, dict) else [str(i) for i in range(len(expected))]
    if not isinstance(value, dict) or set(value) != set(names):
        return None
    if not all(_number(probability) for probability in value.values()):
        return None
    if not math.isclose(sum(value.values()), 1.0, abs_tol=tolerance):
        return None
    return {name: float(value[name]) for name in names}


def _choice(name: Any, probabilities: dict[str, float] | None, confidence: Any) -> Choice | None:
    if (
        not isinstance(name, str)
        or probabilities is None
        or name not in probabilities
        or not _number(confidence)
    ):
        return None
    probability = probabilities[name]
    if probability != max(probabilities.values()):
        return None
    return Choice(name, probability, float(confidence), probabilities)


def _systemone(answer: Any, question: dict) -> Answer | None:
    kind = question["type"]
    if not isinstance(answer, dict) or answer.get("type") != kind:
        return None
    if kind == "noul":
        value = answer.get("noul")
        return float(value) if _number(value) else None
    criteria = question["criteria"]
    if kind == "choice":
        probabilities = _distribution(answer.get("probabilities"), criteria, 0.001)
        return _choice(answer.get("choice"), probabilities, answer.get("confidence"))
    legend = {str(index): level for index, level in enumerate(criteria)}
    value, confidence = answer.get("score"), answer.get("confidence")
    if (
        answer.get("legend") != legend
        or _distribution(answer.get("probabilities"), criteria, 0.001) is None
        or not _number(value, len(criteria) - 1)
        or not _number(confidence)
    ):
        return None
    return Level(float(value), float(confidence))


def _openai(answer: Any, question: dict) -> Answer | None:
    kind = {"noul": "predicate"}.get(question["type"], question["type"])
    if not isinstance(answer, dict) or answer.get("type") != kind:
        return None  # a refusal included: the caller keeps to its ordinary path
    if kind == "predicate":
        value = answer.get("probability")
        return float(value) if _number(value) else None
    rows = answer.get("probabilities")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    criteria = question["criteria"]
    if kind == "choice":
        pairs = [(row.get("value"), row.get("probability")) for row in rows]
        if len({value for value, _ in pairs}) != len(pairs) or not all(isinstance(v, str) for v, _ in pairs):
            return None
        probabilities = _distribution(dict(pairs), criteria, 0.01)
        return _choice(answer.get("choice"), probabilities, answer.get("confidence"))
    levels = {}
    for row in rows:
        index = row.get("value")
        if type(index) is not int or not 0 <= index < len(criteria) or row.get("label") != criteria[index]:
            return None
        levels[str(index)] = row.get("probability")
    value, confidence = answer.get("score"), answer.get("confidence")
    if (
        len(levels) != len(rows)
        or _distribution(levels, criteria, 0.01) is None
        or not _number(value, len(criteria) - 1)
        or not _number(confidence)
    ):
        return None
    return Level(float(value), float(confidence))


def answers(provider: str, data: Any, questions: dict[str, dict]) -> dict[str, Answer] | None:
    """Every question answered and checked, or None: one bad answer and the caller keeps to its path."""
    raw = data.get("answers") if isinstance(data, dict) else None
    if PROVIDERS[provider].wire == "openai":
        if not isinstance(raw, list) or not all(isinstance(item, dict) for item in raw):
            return None
        names = [item.get("name") for item in raw]
        if len(set(names)) != len(names):
            return None
        raw = {item.get("name"): item for item in raw}
        read = _openai
    else:
        read = _systemone
    if not isinstance(raw, dict) or raw.keys() != questions.keys():
        return None
    checked = {}
    for name, question in questions.items():
        answer = read(raw[name], question)
        if answer is None:
            return None
        checked[name] = answer
    return checked


def input_tokens(data: Any) -> int | None:
    """The billed input tokens of one answer, when the provider says (all three do today)."""
    usage = data.get("usage") if isinstance(data, dict) else None
    tokens = usage.get("input_tokens") if isinstance(usage, dict) else None
    return tokens if type(tokens) is int and tokens >= 0 else None


def decision_usage(provider: str, data: Any) -> dict[str, Any]:
    """Only Decisions reports OpenAI cache details. System One reports billed input alone."""
    total = input_tokens(data)
    usage = {"input_tokens": total}
    if PROVIDERS[provider].wire == "openai" and isinstance(data, dict):
        usage = openai_usage(data.get("usage"))
    return usage | {"tokens": total, "output_tokens": 0 if total is not None else None}
