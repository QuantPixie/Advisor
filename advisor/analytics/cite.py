"""Where a statement came from: the markers an analysis carries, and the sources they point at.

The analyst is asked to end a sentence that leans on something with a marker: ``[n123]`` for a
news item it was shown, ``[r2]`` for the second thing it found on the web, ``[d:valuation]`` for a
section of the measured data. These rules keep only the markers that point at something the
analysis really had in front of it, so the page never shows a reference that leads nowhere, and
take them out again wherever the text is used as plain text (alerts, the dossier, a discussion).
"""

from __future__ import annotations

import json
import re
from typing import Any

REF = r"(?:n\d+|r\d+|d:[a-z_]+)"
NAMED = rf"(?<![A-Za-z0-9_]){REF}(?![A-Za-z0-9_])"  # a reference standing on its own, not part of a word
MARKER = re.compile(rf"\[({REF})\]")
# What models actually write: a space before the mark, full-width or lenticular brackets, several
# references in one pair with a comma, a dash or a word between them. Any bracket that names a
# reference is a mark, and the space before it goes with it, whether the mark is kept or dropped.
LOOSE = re.compile(rf"[ \t]*[\[【［]([^\[\]【】［］]*?{NAMED}[^\[\]【】［］]*)[\]】］]")
# The sections of the measured data a statement may lean on: what the reader calls each, and where
# its numbers come from.
SECTIONS: dict[str, tuple[str, str]] = {
    "market": (
        "行情与走势",
        "由行情源的日线和报价计算：涨跌幅、均线、波动、回撤、支撑与压力位，"
        "以及与同行、行业 ETF 和大盘的对照；"
        "偏离大盘的那些日子当时公开了什么，查的是 SEC 的 8-K 和看板存下的新闻",
    ),
    "options": ("期权市场", "行情源的期权链快照：隐含波动、预期波动区间、持仓集中的行权价"),
    "fundamentals": ("基本面", "公司向 SEC 申报的财务报表数据（EDGAR / XBRL）"),
    "valuation": ("估值", "由 SEC 财报数据和现价计算：市值、市盈率、市销率等"),
    "earnings": (
        "财报日程",
        "接入了财报日历时，下一次的日期取自日历所列，公司确认前可能变动；没有接入时按过往财报披露的间隔推算，"
        "不是公司公告的日期；历次财报后的涨跌按 SEC 申报的受理时间（披露业绩的 8-K，没有时是 10-Q 或 10-K）"
        "和行情源的日线计算，期权计入的波幅来自行情源的期权链",
    ),
    "filings": ("SEC 申报", "SEC EDGAR 上近 90 天的申报记录：融资、内部人减持等"),
    "holdability": (
        "可持有性评分",
        "规则引擎按财报与行情打分：判断错了以后拿不拿得住；基金和信托按 SEC 的持仓报告与行情打分",
    ),
    "signals": ("操纵风险信号", "规则引擎按报道来源、消息发布前的价量和申报记录计算"),
    "background": ("背景档案", "此前历次研判为这只股票积累下来的记录"),
    "position": ("你的持仓", "券商账户里的持仓，或你手动填写的持仓"),
}
# Where they said their numbers came from before there was more to say. An advisory keeps the
# words its marks were written with, and they are still put into the reader's language where they are
# shown: so these stay among what the service says.
ORIGINS_BEFORE = (
    "由行情源的日线计算：涨跌幅、均线、波动、回撤、支撑与压力位",
    "按公司过往财报披露的间隔推算，不是公司公告的日期",
    "下一次的日期按过往财报披露的间隔推算，不是公司公告的日期；历次财报后的涨跌按 SEC 8-K 的受理时间和"
    "行情源的日线计算，期权计入的波幅来自行情源的期权链",
    "接入了财报日历时，下一次的日期取自日历所列，公司确认前可能变动；没有接入时按过往财报披露的间隔推算，"
    "不是公司公告的日期；历次财报后的涨跌按 SEC 8-K 的受理时间和行情源的日线计算，"
    "期权计入的波幅来自行情源的期权链",
)
QUOTE_CHARS = 400  # a passage copied from a source: a sentence or two, not the article
# Text that travels on as plain text or as a name for something: never carries a marker.
UNMARKED = ("headline", "background_brief", "background_notes", "research", "watch")
PLAN_MARKED = ("summary", "change", "why", "then")  # in a plan, only the explanations may carry one


def plain(text: str) -> str:
    """The text without its markers."""
    return LOOSE.sub("", text).strip()


def plain_all(value: Any) -> Any:
    """A structure of the analyst's words with every marker taken out."""
    if isinstance(value, str):
        return plain(value)
    if isinstance(value, list):
        return [plain_all(item) for item in value]
    if isinstance(value, dict):
        return {key: plain_all(item) for key, item in value.items()}
    return value


def _letters(text: str) -> str:
    """Only the letters and digits, so the same words compare equal however they were spaced or punctuated."""
    return re.sub(r"[\W_]+", "", text).lower()


def _passages(memo: str) -> str:
    """What a research memo quotes from its sources; all of it when it is raw results, not a memo."""
    try:
        findings = json.loads(memo[memo.index("{") : memo.rindex("}") + 1])["findings"]
        return "\n".join(str(finding.get("quote") or "") for finding in findings)
    except (ValueError, KeyError, TypeError, AttributeError):
        return memo


def quoted(findings: list[dict[str, Any]], memo: str) -> list[dict[str, Any]]:
    """Each finding with the passage it quotes tidied, and kept only where it was really read.

    ``memo`` is the research the analyst was handed when another run did the reading: a passage then
    stands only if that research carries those very words, since the analyst never saw the page.
    Without one the analyst did its own reading and the passage stands as written. A "passage" that
    only repeats the finding itself says nothing about the source and is dropped either way.
    """
    read = _letters(_passages(memo)) if memo.strip() else None

    def passage(finding: dict[str, Any]) -> str:
        quote = " ".join((finding.get("quote") or "").split())[:QUOTE_CHARS]
        words = _letters(quote)
        said = words and words not in _letters(finding["claim"]) and (read is None or words in read)
        return quote if said else ""

    return [finding | {"quote": passage(finding)} for finding in findings]


def _settle_text(text: str, allowed: set[str], used: set[str]) -> str:
    """Markers in their strict form, and only those that point at something real."""

    def kept(match: re.Match[str]) -> str:
        refs = dict.fromkeys(re.findall(NAMED, match[1]))  # in order, once each
        good = [ref for ref in refs if ref in allowed]
        used.update(good)
        return "".join(f"[{ref}]" for ref in good)

    return LOOSE.sub(kept, text)


def settle(
    analysis: dict[str, Any], *, news: dict[str, dict[str, Any]], sections: set[str]
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The analysis with its markers checked, and what each surviving marker points at.

    ``news`` maps the reference of every news item the analyst was shown to that item;
    ``sections`` names the sections of measured data that were actually in the material.
    """
    findings = analysis.get("research") or []
    allowed = {*news, *(f"r{index}" for index in range(1, len(findings) + 1))}
    allowed |= {f"d:{name}" for name in sections if name in SECTIONS}
    used: set[str] = set()

    def walk(value: Any, marked: bool) -> Any:
        if isinstance(value, str):
            return _settle_text(value, allowed, used) if marked else plain(value)
        if isinstance(value, list):
            return [walk(item, marked) for item in value]
        if isinstance(value, dict):
            return {key: walk(item, marked) for key, item in value.items()}
        return value

    def plan(value: Any) -> Any:
        if isinstance(value, list):
            return [plan(item) for item in value]
        if isinstance(value, dict):
            return {
                key: walk(item, True) if key in PLAN_MARKED and isinstance(item, str) else plan(item)
                for key, item in value.items()
            }
        return plain(value) if isinstance(value, str) else value

    settled = {
        key: plan(value) if key == "plan" else walk(value, key not in UNMARKED)
        for key, value in analysis.items()
    }
    sources: dict[str, dict[str, Any]] = {}
    for ref in sorted(used):
        if ref.startswith("n"):
            item = news[ref]
            sources[ref] = {"kind": "news"} | {
                key: item.get(key) for key in ("id", "title", "publisher", "published_at", "url")
            }
        elif ref.startswith("r"):
            sources[ref] = {"kind": "web"} | settled["research"][int(ref[1:]) - 1]
        else:
            label, origin = SECTIONS[ref[2:]]
            sources[ref] = {"kind": "data", "section": ref[2:], "label": label, "origin": origin}
    return settled, sources
