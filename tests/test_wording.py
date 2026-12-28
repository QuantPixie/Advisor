"""The reader's language: Chinese is said as it is written, and another language is looked up by it.

What the service says has one table (``advisor/wording.en.json``) and what the pages say another
(``advisor/web/i18n/en.json``), each keyed by the Chinese it stands for. These tests hold both to the
code: what should be looked up is, what a table holds is still said somewhere, and a translation
fills the slots its Chinese has. How a page finds its texts is ``advisor/web/js/i18n.js``'s to do in
the browser; ``pagetext.py`` reads the pages by the same rules, and the first test here pins those.
"""

from __future__ import annotations

import ast
import json
import re
from glob import glob
from pathlib import Path
from typing import get_args

import pytest
from fastapi.testclient import TestClient
from pagetext import CHINESE, Module, modules

from advisor import tuning, wording
from advisor.analyst import TRIGGERS
from advisor.analytics.cite import ORIGINS_BEFORE, SECTIONS
from advisor.analytics.credibility import (
    JEV_UNRELATED,
    NOISE_RULES,
    PROMO_FLAG,
    REHASH_FLAG,
    TIER_LABELS,
    risk_level,
)
from advisor.analytics.fundamentals import GRADES, NOTABLE, holdability
from advisor.analytics.funds import WEIGHTS as FUND_FACTORS
from advisor.analytics.overlays import NAMES as OPTION_USES
from advisor.analytics.plan import METRICS, YES_OR_NO
from advisor.api import create_app
from advisor.assistant import Assistant
from advisor.backup import FAULTS
from advisor.config import Config
from advisor.connections import PROVIDERS
from advisor.discussion import KINDS
from advisor.dossier import Dossier
from advisor.engine import JEV_LABELS, JEV_USES, OUTAGE_HINTS, Engine
from advisor.event_monitor import HALTED
from advisor.event_watch import HEADLINE_RULES, SOURCE_JUDGES
from advisor.llm import TASKS
from advisor.notify import CHANNELS, LEVELS
from advisor.opencodex import MODES
from advisor.planner import AVAILABILITY, CHECKPOINT_MODES, JUDGES, WEEKDAY_LABELS
from advisor.preferences import ABOUT, ACTING, ALERTS, ANALYSIS, KEY_DATES, LISTED, RISK
from advisor.prompts import CONSULT_WHEN, SYSTEM
from advisor.schemas import EVENT_TYPES, PARTS, STANCES, Scenario
from advisor.sources import mcp
from advisor.sources.moomoo import REFUSALS
from advisor.sources.robinhood import NOT_SIGNED_IN
from advisor.sources.sec import FORMS, ITEMS_8K
from advisor.sources.stream import NewsStream, OrderStream, TradeStream
from advisor.store import STANDING_REPLACED
from advisor.team import PHRASES as TEAM_PHRASES

PACKAGE = Path(wording.__file__).parent
SERVICE_ENGLISH = wording.table("en")
PAGE_ENGLISH: dict[str, str] = json.loads((PACKAGE / "web" / "i18n" / "en.json").read_text(encoding="utf-8"))
SLOT = re.compile(r"\{(\w+)(?:\|[^{}|]*\|[^{}|]*)?\}")  # {name}, or {name|one|many}: a word by the number

# The modules that are in the reader's language: each says so itself, by taking its ``html`` from
# i18n.js. That is every module with words of its own (i18n.js, lib.js and live.js have none), and a
# new one joins them from its first line.
CONVERTED = {
    "combined-accounts.js",
    "allocation.js",
    "relative.js",
    "analysis-timing.js",
    "api.js",
    "app.js",
    "assistant.js",
    "charts.js",
    "cite.js",
    "decision-replay.js",
    "delivery.js",
    "discuss.js",
    "longcard.js",
    "long-actions.js",
    "first-run.js",
    "guide-api.js",
    "guide-orders.js",
    "guide-lessons.js",
    "walkthrough.js",
    "format.js",
    "markdown.js",
    "model-usage.js",
    "model-workflow.js",
    "overlays.js",
    "plan.js",
    "plan-share.js",
    "plangraph.js",
    "pricechart.js",
    "progress.js",
    "prompts.js",
    "queue.js",
    "risk.js",
    "event-watch.js",
    "event-estimate.js",
    "pages/events.js",
    "settings-form.js",
    "ticket.js",
    "trust.js",
    "ui.js",
    "ways.js",
    "wider.js",
    "pages/activity.js",
    "pages/alerts.js",
    "pages/calibration.js",
    "pages/intraday.js",
    "pages/intraday-draft.js",
    "pages/intraday-history.js",
    "pages/intraday-marks.js",
    "pages/local.js",
    "pages/portfolio.js",
    "pages/parallel.js",
    "pages/models.js",
    "pages/news.js",
    "pages/overview.js",
    "pages/settings.js",
    "pages/stock.js",
    "pages/team.js",
}
# Chinese that a converted module shows as it is written whatever the language, and why it may.
AS_WRITTEN = {
    # How an amount and a day are written in Chinese: reached only while Chinese is the language.
    "format.js": {"万亿", "亿", "万", "{0}{1} {2}美元", "{0}{1} 美元", "{0}月{1}日"},
    # A count of tokens in 万 and 亿: written so only while Chinese is the language.
    "model-usage.js": {"{0} 万", "{0} 亿"},
    # The choice of language is named in both at once, so that a reader of either finds it.
    "ui.js": {"语言 · Language"},
    "guide-api.js": {"中文"},
    # What the change note of a first analysis and of a first plan said while the prompts were in Chinese.
    # Advisories on file still say it: compared with, never shown.
    "pages/stock.js": {"首次分析"},
    "plan.js": {"首版计划"},
    # How a count of tokens is written in Chinese, in 万: reached only while Chinese is the language,
    # and counted in thousands otherwise.
    "pages/models.js": {"{0} 万 tokens"},
    "assistant.js": {"{0} 万"},
}
# One Chinese word that is two in English, one on each side: who judged an
# outcome ("the model", in a sentence the service writes) and the page about the models ("Models");
# an order at the market ("at market", in a sentence) and the kind of order on the ticket ("Market").
TWO_WORDS = {"模型", "市价"}

SAMPLE = """\
// 注释里的中文不算
import { html, t } from "./i18n.js";
const TITLES = [t("概览"), "没套 t 的"];  /* 块注释里的也不算 */
const QUOTES = /["'`]引号/;
export const count = (items) => t`共 ${items.length} 件`;
export const held = () => t("持仓", "one stock");
export function Card({ note, items }) {
  return html`<div class="card" title="卡片 ${note}">
    标题
    <b>${items.map((item) => html`<i>第 ${item} 项</i>`)}</b> 结尾 ${t`（${note}）`}
  </div>`;
}
"""


@pytest.fixture(scope="module")
def pages() -> dict[str, Module]:
    return modules()


@pytest.fixture(scope="module")
def spoken() -> tuple[set[str], set[str]]:
    """Every string in the service's code, and those of them handed to ``wording.say`` in so many words."""
    strings: set[str] = set()
    said: set[str] = set()
    for path in sorted(glob(str(PACKAGE / "**" / "*.py"), recursive=True)):
        for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                strings.add(node.value)
            elif isinstance(node, ast.Call) and ast.unparse(node.func) == "wording.say":
                said |= {first.value for first in node.args[:1] if isinstance(first, ast.Constant)}
    # Some labels, including the five grade limits, are constructed at startup.
    strings.update(field.label for field in tuning.FIELDS.values())
    return strings, said


def config(tmp_path) -> Config:
    return Config(
        host="127.0.0.1", port=0, data_dir=tmp_path, password="", public_url="http://advisor.test", demo=False
    )


async def no_background(engine: Engine) -> None:
    """What the service answers is wanted here, not its loops."""


def test_a_page_is_read_for_its_texts_the_way_the_page_itself_looks_them_up():
    texts = Module("sample.js", SAMPLE).texts
    assert {text.key: text.found for text in texts} == {
        "概览": "worn",  # a string in script that wears t
        "没套 t 的": "bare",  # one that does not: shown as written whatever the language
        "共 {0} 件": "worn",  # t as a tag: each value a numbered slot
        "持仓 «one stock»": "worn",  # which of a word's two meanings
        "第 {0} 项": "markup",  # a template inside a value is read too
        "（{0}）": "worn",
        "卡片 {0}": "markup",  # a quoted attribute
        "标题": "markup",  # text between tags, the blanks around it no part of it
        "结尾 {0}": "markup",
    }
    assert {text.key: text.line for text in texts}["标题"] == 9
    # A module that still takes html from lib.js is shown as written, but for what it hands to t.
    earlier = 'import { t } from "./i18n.js";\nimport { html } from "./lib.js";\n'
    earlier += 'export const Old = () => html`<p title="旧页面">${t("套了 t 的")}还没转换</p>`;\n'
    assert {text.key: text.found for text in Module("old.js", earlier).texts} == {
        "旧页面": "bare",
        "套了 t 的": "worn",
        "{0}还没转换": "bare",  # the value before it is part of the text
    }
    assert Module("sample.js", SAMPLE).converted and not Module("old.js", earlier).converted
    # What the page could not look up as it is written is refused, not passed over.
    words = 'import { html, t } from "./i18n.js";\n'
    for unreadable in ('t("两行\\n一句")', "html`<p>文字</p><!-- 模板里的注释 -->`"):
        with pytest.raises(ValueError):
            Module("sample.js", words + unreadable)


def test_chinese_is_said_as_written_and_another_language_is_looked_up_by_it(monkeypatch):
    news = "{symbol} 有 {count} 条新消息"
    english = {"减仓": "Reduce", news: "{count} new {count|story|stories} on {symbol}"}
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)

    assert wording.language() == "zh"
    assert wording.say("减仓") == "减仓" and wording.say(news, symbol="NVDA", count=2) == "NVDA 有 2 条新消息"

    assert wording.use("en") == wording.language() == "en"
    assert wording.say("减仓") == "Reduce"
    assert wording.say(news, symbol="NVDA", count=1) == "1 new story on NVDA"  # its slots in its own order
    assert wording.say(news, symbol="NVDA", count=2) == "2 new stories on NVDA"  # a word by the number
    assert wording.say("表里没有的一句") == "表里没有的一句"  # said in Chinese, never left out
    assert wording.labels({"reduce": "减仓", "new": "新的"}) == {"reduce": "Reduce", "new": "新的"}

    assert wording.use("tlh") == "zh" and wording.say("减仓") == "减仓"  # nobody wrote its table: Chinese


def test_a_limit_set_for_chinese_gives_english_the_room_it_takes(store):
    dossier = Dossier(store, None, {"tuning": tuning.DEFAULTS})
    brief = "x" * 3000  # says in English what 1,000 characters do in Chinese
    assert wording.room(110) == 110
    dossier.learn("NVDA", brief, [], 0)
    assert store.background("NVDA")["brief"] == brief[:1500]
    wording.use("en")
    assert wording.room(110) == 330
    dossier.learn("NVDA", brief, [], 0)
    assert store.background("NVDA")["brief"] == brief


def test_the_labels_of_a_record_are_said_whole_and_the_record_itself_is_left_alone(monkeypatch):
    english = {"上升趋势": "Uptrend", "低": "Low"}
    monkeypatch.setattr(wording, "table", lambda language: {} if language == wording.SOURCE else english)
    record = {
        "trend": {"label": "上升趋势", "score": 45},
        "factors": [{"name": "低", "note": "低于均线"}, None],
        "低": ("低", 1.5, True),
    }
    kept = json.loads(json.dumps(record))
    assert wording.relabelled(record) is record  # in Chinese nothing is looked up
    wording.use("en")
    assert wording.relabelled(record) == {
        "trend": {"label": "Uptrend", "score": 45},
        "factors": [{"name": "Low", "note": "低于均线"}, None],  # a word inside a sentence is no label
        "低": ["Low", 1.5, True],  # and neither is a key
    }
    assert json.loads(json.dumps(record)) == kept


def test_what_the_service_says_in_fixed_words_has_its_english(spoken):
    fixed = {
        *(field.label for field in tuning.FIELDS.values()),
        *(label for label, _, _ in tuning.FIXED.values()),
        *STANCES.values(),
        *EVENT_TYPES.values(),
        *TIER_LABELS.values(),
        *LEVELS.values(),
        *TRIGGERS.values(),
        *(label for _, _, label in GRADES),
        *map(risk_level, range(101)),
        *(label for label in METRICS.values() if CHINESE.search(label)),
        *(label for _, label, _ in YES_OR_NO),  # the two answers of an older plan's question
        *(hint for _, hint in OUTAGE_HINTS),
        *FAULTS.values(),  # why a backup or a restore drill failed, by the key a drill leaves
        *(text for section in SECTIONS.values() for text in section),  # what a mark on measured data opens
        *ORIGINS_BEFORE,  # and what two of them said before: an advisory keeps the words it was written with
        *get_args(Scenario.model_fields["name"].annotation),  # a scenario's name, as the model gives it
        *OPTION_USES.values(),
        *(factor["name"] for factor in holdability({}, {}, None)["factors"]),  # how well a stock holds
        *FUND_FACTORS,  # and how well a fund does
        *NOTABLE.values(),  # a change in the business that has lasted, as it is named
        *KINDS.values(),  # what the reader does in a discussion
        *(task.label for task in TASKS.values()),  # what a model is at, as work says on the way
        *HALTED.values(),  # why trading in a stock stopped, as a finding says it
        *(name for cut in PARTS.values() for name, _ in cut),  # the parts an answer is written in
        *(stream.name for stream in (TradeStream, NewsStream, OrderStream)),
        STANDING_REPLACED,
        *SOURCE_JUDGES.values(),  # who reads a watched text, as Settings and a watch name it
        *HEADLINE_RULES.values(),  # why a rule left a sample headline unread, as a rehearsal says it
        *JEV_LABELS.values(),  # what each decision-model use does, as the Models page lists them
        *(text for use in JEV_USES.values() for text in (use["name"], use["does"])),
        *TEAM_PHRASES,  # the team page: what each role does and what sets it to work
        "你",  # who gave the verdict on an event of a plan, as it is kept and read back
        "模型",
        "指标",
        "、",  # how a list is run together: ``wording.joined``
        # The Settings page: the plan's choices, a rule card's place, label and what it does
        *AVAILABILITY.values(),
        *CHECKPOINT_MODES.values(),
        *JUDGES.values(),
        *WEEKDAY_LABELS.values(),
        *ANALYSIS,
        *ALERTS,
        *ACTING,
        *KEY_DATES,
        *RISK,
        *(listed.label for listed in LISTED.values()),
        *ABOUT.values(),
        # A provider and an alert channel as the forms describe them, and what each says when it fails
        *(provider.about for provider in PROVIDERS.values()),
        *(note for provider in PROVIDERS.values() for _, note in provider.usage),
        *(
            text
            for provider in PROVIDERS.values()
            for role in (provider.market, provider.broker)
            if role
            for text in (
                role.offers,
                role.limits,
                *(said for field in role.fields for said in (field.label, field.hint, field.placeholder)),
            )
            if CHINESE.search(text)
        ),
        *(
            text
            for channel in CHANNELS.values()
            for text in (
                channel.label,
                channel.hint,
                *(said for field in channel.fields for said in (field.label, field.placeholder)),
            )
            if CHINESE.search(text)
        ),
        *(words for _, words in REFUSALS.values() if words),  # what moomoo refused, by its code
        NOT_SIGNED_IN,
        *(
            said
            for step in (mcp.UNREACHABLE, mcp.NOT_FOUND, mcp.REFUSED, mcp.NO_TOKEN)  # signing in, or a call
            for said in step.values()
        ),
        # The news library: a story's flags, and a filing's title
        *(label for label, _ in NOISE_RULES),
        PROMO_FLAG,
        REHASH_FLAG,
        JEV_UNRELATED,
        *(rule[0] for rule in (*ITEMS_8K.values(), *FORMS.values())),
        # The Models page: what a task is for, how readily the advisors are asked, the prompts, opencodex
        *(task.purpose for task in TASKS.values()),
        *(label for label, _ in CONSULT_WHEN.values()),
        *(prompt.title for prompt in SYSTEM.values()),
        *(prompt.about for prompt in SYSTEM.values()),
        *(prompt.caution for prompt in SYSTEM.values() if prompt.caution),
        *MODES.values(),
        # What the assistant looks up, as the reader is told
        *(method.label for method in vars(Assistant).values() if hasattr(method, "label")),
    }
    _, said = spoken
    assert not (fixed | said) - SERVICE_ENGLISH.keys()


def test_every_text_of_a_converted_page_is_looked_up_and_has_its_english(pages):
    assert {name for name, page in pages.items() if page.converted} == CONVERTED
    wrong = []
    for name in sorted(CONVERTED):
        allowed = AS_WRITTEN.get(name, set())
        bare = {text.key: text.line for text in pages[name].texts if text.found == "bare"}
        wrong += [
            f"{name}: no longer there, strike it from AS_WRITTEN: {key}" for key in allowed - bare.keys()
        ]
        wrong += [
            f"{name}:{line} stays Chinese whatever the language, give it t: {key}"
            for key, line in bare.items()
            if key not in allowed
        ]
    # Whatever a page looks up has its English.
    looked_up = [text for page in pages.values() for text in page.texts if text.found != "bare"]
    wrong += [
        f"{text.module}:{text.line} has no English: {text.key}"
        for text in looked_up
        if text.key not in PAGE_ENGLISH
    ]
    assert not wrong, "\n".join(wrong)


def test_a_table_holds_nothing_that_is_no_longer_said(spoken, pages):
    strings, _ = spoken
    assert not SERVICE_ENGLISH.keys() - strings
    on_the_pages = {text.key for page in pages.values() for text in page.texts if text.found != "bare"}
    assert not PAGE_ENGLISH.keys() - on_the_pages


@pytest.mark.parametrize("english", [SERVICE_ENGLISH, PAGE_ENGLISH], ids=["service", "pages"])
def test_a_translation_fills_the_slots_of_its_chinese_and_is_wholly_in_its_language(english):
    for chinese, words in english.items():
        assert set(SLOT.findall(words)) == set(SLOT.findall(chinese)), chinese
        assert not re.search(r"[{}]", SLOT.sub("", words)), chinese  # nothing that only looks like a slot
        assert words.strip() and not CHINESE.search(words), chinese


def test_a_word_both_tables_have_is_the_same_word_in_both():
    shared = SERVICE_ENGLISH.keys() & PAGE_ENGLISH.keys()
    assert {chinese for chinese in shared if SERVICE_ENGLISH[chinese] != PAGE_ENGLISH[chinese]} == TWO_WORDS


def test_the_reader_chooses_the_language_and_the_service_answers_in_it(tmp_path, monkeypatch):
    monkeypatch.setattr(Engine, "start", no_background)
    with TestClient(create_app(config(tmp_path))) as client:
        assert client.get("/api/session").json()["language"] == "zh"  # asked before anybody has signed in
        meta = client.get("/api/meta").json()
        assert meta["languages"] == {"zh": "中文", "en": "English"}  # each named in itself
        assert meta["stances"] == STANCES and meta["triggers"] == TRIGGERS  # Chinese: as the code has it

        for unknown in ("fr", "", None, ["en"]):
            refused = client.put("/api/settings", json={"reader": {"language": unknown}})
            assert refused.status_code == 400 and refused.json()["detail"] == "界面语言只能是：中文 / English"
        assert client.get("/api/session").json()["language"] == "zh"

        chosen = client.put("/api/settings", json={"reader": {"language": "en"}})
        assert chosen.status_code == 200 and client.get("/api/session").json()["language"] == "en"
        meta = client.get("/api/meta").json()
        assert meta["stances"]["reduce"] == "Reduce" and meta["triggers"]["manual"] == "Requested by you"
        fixed = [meta[name] for name in ("stances", "event_types", "tiers", "levels", "triggers")]
        assert not CHINESE.search(json.dumps(fixed, ensure_ascii=False))
        refused = client.put("/api/settings", json={"reader": {"language": "fr"}})
        assert refused.json()["detail"] == "The language can only be one of: 中文 / English"


def test_the_language_chosen_is_kept_and_the_environment_only_says_where_it_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(Engine, "start", no_background)
    monkeypatch.setenv("ADVISOR_LANGUAGE", "en")
    with TestClient(create_app(config(tmp_path))) as client:
        assert client.get("/api/session").json()["language"] == "en"  # nothing chosen yet: the environment's
        assert client.put("/api/settings", json={"reader": {"language": "zh"}}).status_code == 200
    with TestClient(create_app(config(tmp_path))) as client:  # the service started again
        assert client.get("/api/session").json()["language"] == "zh"  # the reader's choice outlasts it
    monkeypatch.setenv("ADVISOR_LANGUAGE", "tlh")
    with TestClient(create_app(config(tmp_path / "another"))) as client:
        assert client.get("/api/session").json()["language"] == "zh"  # a language nobody wrote: Chinese
