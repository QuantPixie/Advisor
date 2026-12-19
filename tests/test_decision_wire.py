"""One question means the same to every decision model: System One as it is, OpenAI's names at the edge."""

from __future__ import annotations

import pytest

from advisor import decision_wire as wire
from advisor.jev import choice, noul, score

QUESTIONS = {
    "relevant:XYZ": choice("Relation to XYZ?", {"subject": "About XYZ.", "mention": "Named in passing."}),
    "promotional": noul("Does it promote the stock?"),
    "importance": score("How consequential?", ["Routine.", "Limited.", "Major."]),
}
STATE = {"title": "XYZ wins a contract", "companies": {"XYZ": "XYZ Corp"}}


def openai_answers(**overrides):
    answers = [
        {
            "type": "choice",
            "name": "relevant:XYZ",
            "choice": "subject",
            "probabilities": [
                {"value": "subject", "probability": 0.9},
                {"value": "mention", "probability": 0.1},
            ],
            "confidence": 0.8,
        },
        {"type": "predicate", "name": "promotional", "probability": 0.05},
        {
            "type": "score",
            "name": "importance",
            "score": 1.2,
            "probabilities": [
                {"value": 0, "label": "Routine.", "probability": 0.1},
                {"value": 1, "label": "Limited.", "probability": 0.6},
                {"value": 2, "label": "Major.", "probability": 0.3},
            ],
            "confidence": 0.5,
        },
    ]
    for answer in answers:
        answer.update(overrides.get(answer["name"], {}))
    return {"model": "gpt-6-luna", "answers": answers, "usage": {"input_tokens": 321, "output_tokens": 0}}


def test_system_one_providers_take_the_question_as_it_is():
    for provider, model in (("typesafe", "jev-latest"), ("liquid", "d1.3-ultra")):
        assert wire.request(provider, model, STATE, QUESTIONS) == {
            "model": model,
            "state": STATE,
            "questions": QUESTIONS,
        }


def test_openai_is_asked_the_same_questions_under_its_own_names():
    body = wire.request("openai", "gpt-6-luna", STATE, QUESTIONS)
    assert body["model"] == "gpt-6-luna"
    assert body["input"] == [{"role": "user", "content": [{"type": "input_json", "data": STATE}]}]
    assert body["questions"] == [
        {
            "type": "choice",
            "name": "relevant:XYZ",
            "instructions": "Relation to XYZ?",
            "choices": [
                {"value": "subject", "description": "About XYZ."},
                {"value": "mention", "description": "Named in passing."},
            ],
        },
        {"type": "predicate", "name": "promotional", "instructions": "Does it promote the stock?"},
        {
            "type": "score",
            "name": "importance",
            "instructions": "How consequential?",
            "levels": [{"label": "Routine."}, {"label": "Limited."}, {"label": "Major."}],
        },
    ]
    assert wire.request("openai", "gpt-6-luna", "plain text", QUESTIONS)["input"] == "plain text"


def test_openai_answers_come_back_as_the_service_reads_every_answer():
    data = openai_answers()
    answers = wire.answers("openai", data, QUESTIONS)
    assert answers == {
        "relevant:XYZ": wire.Choice("subject", 0.9, 0.8, {"subject": 0.9, "mention": 0.1}),
        "promotional": 0.05,
        "importance": wire.Level(1.2, 0.5),
    }
    assert wire.input_tokens(data) == 321


@pytest.mark.parametrize(
    "overrides",
    [
        {"promotional": {"type": "refusal", "probability": None}},  # a refusal: the caller keeps its path
        {"relevant:XYZ": {"choice": "mention"}},  # the choice is not the likeliest option
        {"relevant:XYZ": {"probabilities": [{"value": "subject", "probability": 0.9}]}},  # an option missing
        {"importance": {"probabilities": [{"value": 0, "label": "Other.", "probability": 1.0}]}},
        {"importance": {"score": 7}},  # beyond the scale
        {"promotional": {"probability": 1.5}},
    ],
)
def test_one_bad_openai_answer_sets_the_whole_reply_aside(overrides):
    assert wire.answers("openai", openai_answers(**overrides), QUESTIONS) is None


def test_a_reply_that_names_a_question_twice_or_misses_one_is_set_aside():
    data = openai_answers()
    assert wire.answers("openai", data | {"answers": data["answers"][:2]}, QUESTIONS) is None
    assert (
        wire.answers("openai", data | {"answers": [*data["answers"], data["answers"][0]]}, QUESTIONS) is None
    )


def test_providers_name_their_models_and_where_a_key_comes_from():
    assert wire.model_id("liquid", "d1.3-ultra") == "liquid/d1.3-ultra"
    assert wire.known("openai", "gpt-6-luna") and not wire.known("openai", "d1.3-ultra")
    assert {provider.env for provider in wire.PROVIDERS.values()} == {
        "TYPESAFE_API_KEY",
        "OPENAI_API_KEY",
        "LIQUID_API_KEY",
    }
    assert wire.PROVIDERS[wire.DEFAULT_PROVIDER].models[0] == "jev-latest"
