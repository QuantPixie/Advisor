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
from collections.abc import Iterable
from typing import Any

from ..schemas import Memo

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


MARKDOWN_LINK = re.compile(r"\[(.+?)\]\((\S+?)\)")
QUOTATION = str.maketrans("“”‘’", "\"\"''")


def source_link(source: str, url: str) -> tuple[str, str]:
    """Apply the same Markdown and clickable-link rules to the memo and the final analysis."""
    if linked := MARKDOWN_LINK.fullmatch(source.strip()):
        source, url = linked[1], url or linked[2]
    return source.strip(), url if url.startswith(("https://", "http://")) else ""


def _text(text: str) -> str:
    return " ".join(text.split()).translate(QUOTATION)


def quoted(
    findings: list[dict[str, Any]], memo: str, *, state: str = "", checks: Iterable[dict[str, str]] = ()
) -> list[dict[str, Any]]:
    """Match one complete excerpt at its own source. Never attest to the underlying page.

    What was found on that page is ``checks``' to say (``pagereader.checked``), and only for the very
    excerpt and source it was found for. A finding without one says nothing of its page.

    Even substring matches can drop a leading minus or a trailing percent sign. Only spacing
    and typographic quotation marks may differ. Raw results and direct reads remain leads.
    """
    passages = set()
    pages = {
        (check["source"], check["url"], _text(check["quote"])): {
            key: check[key] for key in ("status", "url", "at")
        }
        for check in checks
    }
    if state in ("", "complete", "reused") and "{" in memo:
        try:
            # Older memos omitted the list of unverified leads.
            fields = json.loads(memo[memo.index("{") :])
            details = Memo.model_validate({"unverified": []} | fields)
        except ValueError:
            pass
        else:
            for item in details.findings:
                source, url = source_link(item.source, item.url)
                if source and url and item.quote:
                    passages.add((source, url, _text(item.quote)))

    def passage(finding: dict[str, Any]) -> dict[str, Any]:
        quote = " ".join((finding.get("quote") or "").split())
        words = _text(quote)
        status = "missing"
        if words and words not in _text(finding["claim"]):
            identity = source_link(finding["source"], finding["url"])
            if (*identity, words) in passages and len(quote) <= QUOTE_CHARS:
                status = "memo"
            elif not memo.strip() and not state:
                status = "unverified"
            elif (state == "interrupted" or (not state and "{" not in memo)) and words in _text(memo):
                status = "unverified"
            else:
                status = "mismatch"
        page = pages.get((*source_link(finding["source"], finding["url"]), words))
        return {key: value for key, value in finding.items() if key != "page_check"} | {
            **({"page_check": page} if page and status == "memo" else {}),
            "quote": quote[:QUOTE_CHARS] if status in ("memo", "unverified") else "",
            "quote_status": status,
        }

    return [passage(finding) for finding in findings]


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
    # A literal [r1] in an excerpt or URL is source text, never a generated marker.
    for original, kept in zip(findings, settled.get("research") or [], strict=True):
        kept.update(
            {key: original[key] for key in ("quote", "source", "url", "page_check") if key in original}
        )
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
