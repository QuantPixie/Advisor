"""What a model is told is in English, and what it is told to write for the reader is in their language.

The prompts, the fields of an answer, the tools and the words around a material are English whatever the
pages are in. A label that was measured (a trend, a grade) is kept in Chinese, because rules go by it, and
is said in the reader's language where it is handed to a model, which writes for that reader.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import re
from typing import Any

import pytest
from pagetext import CHINESE
from pydantic import BaseModel, ValidationError
from test_service import a_live_plan, asking
from test_service import engine as engine

import advisor
from advisor import consult, evidence, llm, pagereader, prompts, wording
from advisor.analyst import MEASURED
from advisor.analytics.peers import THEMES
from advisor.assistant import Assistant
from advisor.schemas import SCENARIOS, Scenario, TriageVerdict, as_asked, strict_schema


def chinese(value: Any) -> list[str]:
    """Every text with Chinese in it, however deep in ``value``, its keys included."""
    if isinstance(value, str):
        return [value] if CHINESE.search(value) else []
    if isinstance(value, dict):
        return [text for pair in value.items() for part in pair for text in chinese(part)]
    if isinstance(value, list | tuple | set | frozenset):
        return [text for item in value for text in chinese(item)]
    return []


def test_every_fixed_text_a_model_reads_is_in_english():
    told: dict[str, Any] = {f"prompt {name}": prompt.text for name, prompt in prompts.SYSTEM.items()}
    told |= {
        f"tool {method.__name__}": method.spec
        for method in vars(Assistant).values()
        if hasattr(method, "spec")
    }
    for found in pkgutil.walk_packages(advisor.__path__, "advisor."):
        if found.name == "advisor.__main__":
            continue
        module = importlib.import_module(found.name)
        told |= {
            f"answer {found.name}.{name}": shape.model_json_schema()
            for name, shape in vars(module).items()
            if isinstance(shape, type) and issubclass(shape, BaseModel) and shape.__module__ == found.name
        }
    assert len(told) > 100  # the walk found the answers a model is asked for
    told["advisors"] = [consult.TOOL, prompts.CONSULT_NOTE, [how for _, how in prompts.CONSULT_WHEN.values()]]
    told["parts"] = [
        prompts.PART_FIRST,
        prompts.PART_NEXT,
        prompts.PART_HEARD,
        [*prompts.PART_NAMES.values()],
    ]
    told["corrections"] = [prompts.MANY_STORIES, prompts.DRAFT_EDITS]
    told["research"] = [prompts.research_brief(10), prompts.MEMO_NOTES, llm.RESEARCH_MEMO_REQUEST]
    told["readers"] = [pagereader.SPEC, evidence.TOOLS, evidence.MATERIAL, evidence.PRICE_DATA]
    told["funds to choose from"] = THEMES
    # The tool that files a remark of the reader's says how one begins in Chinese, and nothing else does.
    told["tool propose_analysis"] = json.loads(
        json.dumps(told["tool propose_analysis"], ensure_ascii=False).replace("“读者”", "")
    )
    assert {what: texts for what, text in told.items() if (texts := chinese(text))} == {}


def test_the_language_note_names_only_what_a_chinese_page_says():
    words = {"按原计划继续", "应用", "编排并回测", "操作卡片", "事件狙击"}
    for language, expected in (("en", set()), ("zh", words)):
        wording.use(language)
        notes = [prompts.advisor_note(), *map(prompts.language_note, llm.TASKS)]
        assert {run for note in notes for run in re.findall(r"[\u4e00-\u9fff]+", note)} == expected


def test_an_answer_is_asked_for_in_english_and_kept_under_the_names_on_file():
    case = {"probability": 30, "price_low": 90, "price_high": 110, "horizon_days": 60}
    case |= {"narrative": "Orders grow.", "trigger": "Guidance raised"}
    assert strict_schema(Scenario)["properties"]["name"]["enum"] == [*SCENARIOS] == ["bull", "base", "bear"]
    for asked, kept in SCENARIOS.items():
        # What is on file is still read, and a model is shown it as it would be asked for it.
        (written, filed) = (Scenario(name=name, **case).model_dump() for name in (asked, kept))
        assert written == filed == {"name": kept} | case
        assert as_asked({"scenarios": [filed], "stance": "buy"}) == {
            "scenarios": [{"name": asked} | case],
            "stance": "buy",
        }
        assert filed["name"] == kept  # showing it changes nothing that is kept
    with pytest.raises(ValidationError):
        Scenario(name="worst", **case)

    shape = strict_schema(TriageVerdict)
    assert "summary" in shape["required"] and "summary_zh" not in shape["properties"]
    story = {"id": 1, "relevant": True, "importance": 60, "sentiment": 20, "event_type": "guidance"}
    story |= {"novelty": "new", "promotional": False}
    for name in ("summary", "summary_zh"):
        assert TriageVerdict(**story, **{name: "Guidance raised."}).summary_zh == "Guidance raised."


async def test_what_was_measured_reaches_a_model_in_the_readers_language_and_is_kept_in_chinese(engine):
    point = asking(None, "Investor day", "Was a funding gap disclosed?", "Sell half", "Carry on", id="e1")
    _, _, watch, _ = await a_live_plan(engine, checkpoints=[point])
    read, kept = {}, {}
    for language in ("zh", "en"):
        engine.apply_settings({"reader": {"language": language}})
        advisory = await engine.analyst.analyse(watch, trigger="manual", news_ids=[])
        material, _ = evidence.unpack(engine.llm.prompts[-1])
        (asked,) = engine.planner.view("NVDA", None)["checkpoints"]
        await engine.planner._judge(advisory, advisory["analysis"]["plan"], asked)
        assert engine.llm.calls[-1].startswith("checkpoint")
        judged = json.loads(engine.llm.prompts[-1].split("\n", 1)[1])
        read[language] = {key: material[key] for key in MEASURED} | {"judged": judged["market"]}
        kept[language] = advisory["context"]
    english = wording.table("en")
    assert chinese(read["en"]) == []
    for part in ("market", "judged"):
        trend = read["zh"][part]["trend"]
        assert chinese(trend) and read["en"][part]["trend"] == trend | {"label": english[trend["label"]]}
    grade = read["zh"]["holdability"]
    assert read["en"]["holdability"]["label"] == english[grade["label"]]
    assert [row["name"] for row in read["en"]["holdability"]["factors"]] == [
        english[row["name"]] for row in grade["factors"]
    ]
    for label in (
        lambda context: context["holdability"]["label"],
        lambda context: context["signals"]["level"],
        lambda context: context["market"]["trend"]["label"],
        lambda context: context["evidence"]["market"]["trend"]["label"],
    ):
        assert label(kept["en"]) == label(kept["zh"]) and chinese(label(kept["en"]))
