"""Build language-specific views of already reviewed documents, never account data.

Only display strings can change. Source links, symbols, market values, logic
keys and references are retained. The signed source archive remains available
for explicit comparison. No inference is performed in the browser.
"""

from __future__ import annotations

import calendar
import hashlib
import json
import re
import sqlite3
from functools import cache
from pathlib import Path
from typing import Any

from advisor import wording

from .bundle import expected
from .disclosure import check_document
from .presentation import read, write
from .privacy import ABRIDGED, PARTIAL, checked
from .projection import UNTITLED
from .translation import (
    DATE_EN,
    HAN,
    HIDDEN,
    MASK,
    MONTH_AND_YEAR,
    WORD,
    chunks,
    identity,
    issue,
    prepare,
    prepare_zh,
)

FIELDS = frozenset(
    "alternative appendix background_brief basis body brief built_in caveats change change_from_previous "
    "claim confirm_by content detail drivers event evidence exit_condition flags guardrails headline holders "
    "if_no if_unknown if_yes instrument_choice label later_claim level mood moved name narrative non_holders "
    "note notes opinion origin person plan_candidate_reasons prior_claim publisher question quote reasoning "
    "red_flags review_response risks searches skipped source strategy_note summary summary_zh term_structure "
    "text then thesis title trend trigger valuation_view verdict watch what when why worst_case description "
    "reason message limitations preferred hint action strategy_name subtitle next strategy_state "
    "discounted countercase falsifier success delay failure".split()
)
# Proper names and verbatim searches are useful as written in the source. In a
# Chinese installation translate full English prose, not symbols or protocol data.
PROSE = FIELDS - set(
    "label level mood name source origin person publisher trigger searches "
    "trend term_structure action next strategy_state".split()
)
PARTLY = {PARTIAL: "\n[Some steps withheld]", ABRIDGED: "\n[Some conditions withheld]"}
SENTINELS = {"change": "首版计划", "change_from_previous": "首次分析"}
SCENARIOS = {"乐观", "基准", "悲观"}
GLOSSARY = {
    MASK: HIDDEN,
    "持有者可继续持有": "Holders can continue to hold",
    "若有看跌保护，可保留": "If protected by puts, keep that protection",
    "若有相应看跌期权，可行权交股。": "Holders of matching puts can exercise them to deliver the shares.",
    "若持有相应期权，应在券商截止前处理。": "Option holders should act before the broker’s cutoff.",
    "若须退出，正股与期权一并处理。": "If an exit is needed, handle the shares and options together.",
    "超预期": "Above expectations",
    "符合预期": "In line with expectations",
    "不及预期": "Below expectations",
    "没有正式文件": "No official filing",
    "仍未提交": "Still not filed",
    "出现正式处罚": "Formal penalties announced",
    "宣布重述": "Restatement announced",
    "没有宣布重述": "No restatement announced",
    "未见正式执法": "No formal enforcement action",
    "黄仁勋": "Jensen Huang",
    "首席会计官": "Chief Accounting Officer",
    "快讯": "News flash",
    "财联社": "Cailian Press",
    "华尔街见闻": "Wall Street CN",
    "智通财经": "Zhitong Finance",
    "富途资讯": "Futu News",
    "富途資訊": "Futu News",
    "富途牛牛": "Futu",
    "格隆汇": "Gelonghui",
    "金十数据": "Jin10",
    "新浪科技": "Sina Tech",
    "腾讯科技": "Tencent Tech",
    "朝日新聞": "The Asahi Shimbun",
    "美联社": "Associated Press",
    "路透社": "Reuters",
    "联合早报": "Lianhe Zaobao",
    "彭博社": "Bloomberg",
    "技术分析": "Technical analysis",
    **{chinese: english for english, chinese in UNTITLED.values()},
}


@cache
def vocabulary():
    source = Path(wording.__file__).parent / "web/i18n/en.json"
    return {**json.loads(source.read_text(encoding="utf8")), **wording.table("en"), **GLOSSARY}


# Formulaic wire headlines often consist of an OCC identifier, a month,
# a strike and a fixed description. None of them needs inference.
EXCHANGE_CODE = r"[A-Z]{1,6}\d{6}[CP]\d{8}"
INSTRUMENT = (
    r"(?P<symbol>[A-Z]{1,6}) (?P<month>[A-Za-z]{3}) (?P<year>20\d{2}) "
    r"(?P<strike>\d+(?:\.\d+)?) (?P<right>put|call)"
)
EXCHANGE_PAGE = re.compile(
    rf"(?:{INSTRUMENT} )?\((?P<contract>{EXCHANGE_CODE})\) "
    r"(?P<page>Interactive Stock Chart|Stock Historical Prices (?:and|&) Data|"
    r"Stock Price, News, Quote (?:and|&) History)(?P<source> [-–] Yahoo Finance)?",
    re.I,
)
EXCHANGE_FIRST = re.compile(
    rf"(?P<contract>{EXCHANGE_CODE}) Interactive Stock Chart \| {INSTRUMENT} Stock"
    r"(?P<source> [-–] Yahoo Finance)?",
    re.I,
)


def contract_title(title: str) -> str | None:
    m = EXCHANGE_PAGE.fullmatch(title) or EXCHANGE_FIRST.fullmatch(title)
    if not m:
        return None
    symbol = m["symbol"]
    code = m["contract"]
    parts = []
    if symbol:
        if m["month"].title() not in calendar.month_abbr or not code.startswith(symbol):
            return None
        month = tuple(calendar.month_abbr).index(m["month"].title())
        right = "看涨" if m["right"].lower() == "call" else "看跌"
        parts.append(f"{symbol} {m['year']}年{month}月 {m['strike']} {right}期权")
    parts.append(f"（{code}）")
    page = m.groupdict().get("page", "Interactive Stock Chart").lower()
    if "historical" in page:
        parts.append("历史价格与数据")
    elif "news" in page:
        parts.append("价格、新闻、报价与历史记录")
    else:
        parts.append("交互式行情图")
    if m["source"]:
        parts.append(" - Yahoo 财经")
    return "".join(parts)


def standalone_date(text: str) -> bool:
    value = text.removesuffix(".")
    return bool(DATE_EN.fullmatch(value) or MONTH_AND_YEAR.fullmatch(value))


def static(text: str, lang: str) -> str | None:
    if lang == "zh":
        if standalone_date(text):
            return prepare_zh(text).removesuffix(".") + ("。" if text.endswith(".") else "")
        return dict(UNTITLED.values()).get(text) or contract_title(text)
    if m := re.fullmatch(r"(\d+(?:\.\d+)?)再补", text):
        return f"Add to the position at {m[1]}"
    if re.fullmatch(r"市值约 \d+(?:\.\d+)? (?:万亿|亿|万)?美元", text):
        source = prepare(text)
        amount = source.removeprefix("市值约").strip()
        result = wording.table("en")["市值约 {amount}"].format(amount=amount)
        if not issue(source, result, "en"):
            return checked(result)
    exact = vocabulary().get(text)
    if exact and "{" not in exact and not HAN.search(exact):
        return exact
    if m := re.fullmatch(r"按可识别的转载关系合并后有 (\d+) 个来源", text):
        return f"{m[1]} sources after grouping identifiable republications"
    if m := re.fullmatch(r"近 (\d+) 天有 (\d+) 份内部人拟减持申报", text):
        return f"{m[2]} insider sale notices in the past {m[1]} days"
    return None


def needs(text: str, lang: str, field: str) -> bool:
    if lang == "en":
        return bool(HAN.search(text))
    # Data dictionaries in SEC feeds are identifiers and XBRL namespace
    # bindings, not prose. Do not translate or reformat their values.
    if (
        "xbrli:" in text
        and "iso4217:" in text
        and "http://fasb.org/" in text
        and not re.search(r"\b[A-Za-z]{3,}\s+[A-Za-z]{3,}\s+[A-Za-z]{3,}\b", text)
    ):
        return False
    if field not in PROSE or text.startswith(("http://", "https://")):
        return False
    if standalone_date(text.strip()):
        return True
    if HAN.search(text):
        # Some feeds prepend or append a short source note in Chinese to
        # full English news copy. Leave quoted names of works and bills alone.
        return field in ("content", "summary", "title") and len(WORD.findall(text)) > max(
            10, len(HAN.findall(text)) * 3
        )
    return len(WORD.findall(text)) >= (
        2 if field in ("title", "content", "summary", "claim", "headline") else 4
    ) and (" " in text or "\n" in text)


class Languages:
    """Cache by phrase, but attribute every rejected occurrence to its own item."""

    def __init__(self, targets: dict[str, str], *, prior: frozenset[str] = frozenset()):
        self.targets = targets
        self.prior = prior
        self.verified: set[str] = set()
        self.pending: dict[str, tuple[str, str, bool]] = {}
        self.errors: dict[str, str] = {}
        self.resolved: dict[tuple[str, str, bool, str], str] = {}
        self.used: set[str] = set()
        self.counts = {"zh": 0, "en": 0}
        self.failures = 0
        self.rejected: set[tuple[str, str, bool, str]] = set()
        self.in_document: set[tuple[tuple[str, ...], str]] = set()

    def fragment(self, text: str, lang: str, private: bool) -> str:
        key = identity(text, lang)
        target = self.targets.get(key, "")
        # identity binds the exact source, language and translator policy.
        # A vendor headline cannot confer approval on a report caption.
        receipt = hashlib.sha256(f"{key}:{int(private)}:{target}".encode()).hexdigest()
        if receipt not in self.verified and (not target or receipt not in self.prior):
            reason = issue(text, target, lang)
            if not reason and private:
                try:
                    checked(target)
                except ValueError:
                    reason = "privacy"
            if reason:
                self.failures += 1
                self.errors[key] = reason
                self.pending[key] = (lang, text, private or (key in self.pending and self.pending[key][2]))
                return ""
        self.verified.add(receipt)
        self.used.add(key)
        return target

    def line(self, value: str, lang: str, private: bool, field: str) -> str:
        if not value.strip() or not needs(value, lang, field):
            return value
        if fixed := static(value.strip(), lang):
            return fixed
        out = []
        for item in chunks(value):
            chunk = item.strip()
            if not chunk:
                continue
            if fixed := static(chunk, lang):
                out.append(fixed)
                continue
            src = prepare(chunk) if lang == "en" else chunk
            if not needs(src, lang, field):
                out.append(src)
                continue
            if lang == "zh":
                src = prepare_zh(src)
            out.append(self.fragment(src, lang, private))
        return (" " if lang == "en" else "").join(out)

    def local(self, value: str, lang: str, private: bool, field: str):
        if note := next((note for note in PARTLY if value.endswith(note)), None):
            # The note is in Chinese whatever the language of the text before it.
            text = value.removesuffix(note)
            translated = self.local(text, lang, private, field)
            if (lang, text, private, field) in self.rejected:
                self.rejected.add((lang, value, private, field))
            return translated + (PARTLY[note] if lang == "en" else note)
        if not needs(value, lang, field):
            return value
        if field not in FIELDS:
            raise ValueError("unrecognized display field: " + field[:60])
        key = (lang, value, private, field)
        if key not in self.resolved:
            before = self.failures
            translated = "\n".join(self.line(p, lang, private, field) for p in value.split("\n"))
            if self.failures != before:
                self.rejected.add(key)
            self.resolved[key] = translated
            self.counts[lang] += 1
        return self.resolved[key]

    def adapt(self, value: Any, lang: str, *, private: bool = True, path: tuple[str, ...] = ()) -> Any:
        if isinstance(value, list):
            return [self.adapt(v, lang, private=private, path=path) for v in value]
        if isinstance(value, dict):
            result = {}
            for k, v in value.items():
                protected = private
                if not path and k in ("news_page", "recent", "facts"):
                    protected = False
                if k == "advisories":
                    protected = True
                result[k] = self.adapt(v, lang, private=protected, path=(*path, k))
            return result
        if not isinstance(value, str):
            return value
        field = path[-1] if path else ""
        # These values drive the product's native colour map and first-version
        # checks. They are localized by scenarioName or never drawn.
        if (
            (path[-2:] == ("scenarios", "name") and value in SCENARIOS)
            or value == SENTINELS.get(field)
            or path == ("meta", "languages", "zh")
            or field in ("url", "prior_url")
        ):
            return value
        translated = self.local(value, lang, private, field)
        if self.rejected and (lang, value, private, field) in self.rejected:
            self.in_document.add((path, value))
        return translated


def catalogue(source: Path, target: Path | None, translator: Languages, *, rejected=None) -> dict:
    """Never edit a live seal or its unmodified archive in place."""
    if target is not None and (source.resolve() == target.resolve() or any(target.iterdir())):
        raise ValueError("use an empty staging directory for localized files")
    index = read(source, "index")
    if "languages" in index:
        raise ValueError("already localized")
    for name in sorted(expected(index) - {"index"}):
        raw = read(source, name)
        if name.startswith("results-"):
            # Numeric public results are shared across languages and checked in full at seal.
            if target is not None:
                write(target, name, raw)
            continue
        check_document(name, raw)
        archive = name.startswith(("news-", "stories-"))
        if archive and target is not None:
            write(target, name, raw)
        for lang in ("en", "zh") if archive else (name[:2],):
            doc = lang + "-" + name if archive else name
            translator.in_document.clear()
            value = translator.adapt(raw, lang, private=not archive and not name.endswith("-defaults"))
            if translator.in_document and rejected is not None:
                rejected.inspect(doc, raw, translator.in_document)
            if target is not None and not translator.pending:
                check_document(doc, value)
                write(target, doc, value)
    if target is not None and not translator.pending:
        write(target, "index", {**index, "languages": ["en", "zh"]})
    return {
        "texts": translator.counts,
        "translated": len(translator.used),
        "missing": len(translator.pending),
    }


def read_targets(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    if path.is_symlink() or not path.is_file():
        raise ValueError("invalid translation cache")
    from contextlib import closing

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        return dict(db.execute("SELECT id,value FROM target"))
