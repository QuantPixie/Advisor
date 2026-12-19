"""What a Codex run sends the provider: a schema strict output turns away fails the whole request."""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from types import SimpleNamespace

from pydantic import BaseModel

import advisor
from advisor import codexrun, community
from advisor.narration import Progress, narrated
from advisor.schemas import parts, strict_schema


def test_every_shape_a_model_answers_in_is_one_strict_output_takes():
    # API request bodies and community files are reader inputs. CommunityInput descendants
    # validate the portable file format. No model is asked to produce any of them.
    shapes = {
        value
        for info in pkgutil.walk_packages(advisor.__path__, "advisor.")
        if info.name != "advisor.api"
        for value in vars(importlib.import_module(info.name)).values()
        if inspect.isclass(value)
        and issubclass(value, BaseModel)
        and value.__module__.startswith("advisor")
        and not issubclass(value, community.CommunityInput)
    }
    shapes |= {part for shape in list(shapes) for _, part, _ in parts(shape)}
    assert [shape.__name__ for shape in shapes if not codexrun.strict(strict_schema(shape))] == []


def test_an_open_object_is_not_sent_as_a_response_format():
    assert not codexrun.strict({"type": "object"})
    assert not codexrun.strict({"type": "object", "properties": {"a": {"type": "string"}}, "required": []})
    closed = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]}
    assert codexrun.strict(closed | {"additionalProperties": False})


def test_the_answer_takes_the_place_of_the_thinking_shown_before_it():
    progress = Progress(lambda change: None)
    heard = codexrun._Listener(True, {}, False)
    with narrated(progress.hear):
        heard.hear("item/reasoning/summaryTextDelta", SimpleNamespace(delta="Weighing the filing"))
        assert progress.view()["writing"] == "Weighing the filing"
        heard.hear("item/agentMessage/delta", SimpleNamespace(item_id="m", delta="营收"))
        heard.hear("item/agentMessage/delta", SimpleNamespace(item_id="m", delta="增长"))
    assert progress.view()["writing"] == "营收增长"
    assert heard.written == ["营收", "增长"]


def test_disclosure_credentials_are_omitted_from_codex_and_proxy_processes(tmp_path, monkeypatch):
    from advisor.opencodex import Opencodex

    keys = {"ALPHA_API_KEY", "SOSO_API_KEY"}
    for k in keys:
        monkeypatch.setenv(k, "fixture-only")
    monkeypatch.setenv("EXAMPLE_ENV", "keep")
    proxy = Opencodex(tmp_path, {"mode": "standalone", "port": 0})
    for env in (proxy.environment(), codexrun.environment(tmp_path, "placeholder", {})):
        assert not (env.keys() & keys)
        assert env["EXAMPLE_ENV"] == "keep"
