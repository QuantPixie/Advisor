"""Evidence submitted for a checkpoint, the calculations on it and the limits of a finding."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .. import wording
from . import checkpoints
from .price_words import CJK

# One full quarterly release and one full earnings call should fit together. Do not silently
# treat an excerpt as proof of what a speaker did not say.
DOCUMENT_BUDGET = 150_000
ORDER = (
    "release",
    "call",
    "order",
    "pce",
    "cpi",
    "jobs",
    "fed",
    "previous_statement",
    "previous_projections",
    "minutes",
    "projections",
    "remarks",
    "presentation",
    "agreement",
    "announcement",
    "filing",
    "analyst_call",
    "partial_call",
    "translated_call",
    "attachment",
    "article",
)
NUMBERS = ("first", "second", "third", "fourth")
PERIOD = (
    r"(first|second|third|fourth|1st|2nd|3rd|4th)\s+(?:fiscal\s+)?quarter"
    r"\s+(?:of\s+)?(?:fiscal\s+(?:year\s+)?)?(20\d\d)\b"
)


_CALL = re.compile(r"电话会|\b(?:earnings|results|conference|main) call\b", re.I)
_RELEASE = re.compile(r"业绩稿|新闻稿|财报稿|\b(?:press|earnings|results) release\b", re.I)
_REMARKS = re.compile(r"\bprepared (?:remarks|comments)\b", re.I)
_CONSENSUS = re.compile(
    r"一致预期|市场共识|超预期|市场预期|发布前.*预期|\b(?:consensus|market "
    r"expectations?|pre[- ]release estimates?)\b",
    re.I,
)


def _nand_shipments(text: str) -> bool:
    return ("NAND" in text and "出货" in text) or bool(
        re.search(r"\bNAND\b", text, re.I) and re.search(r"\b(?:shipments?|bit volume)\b", text, re.I)
    )


def compact(text: str) -> str:
    return " ".join(text.split())


def report_period(text: str) -> str:
    """Keep existing release matches in both plan languages, then try additional English titles."""
    head = compact(text[:2000]).lower()
    options = []
    if m := re.search(
        r"\b(?:fiscal\s+)?(20\d\d)(?:\s+fiscal)?\s+(" + "|".join(NUMBERS) + r")\s+quarter", head
    ):
        options.append((m.start(), f"{m[1]}Q{NUMBERS.index(m[2]) + 1}"))
    if m := re.search(PERIOD, head):
        num = str(NUMBERS.index(m[1]) + 1) if m[1] in NUMBERS else m[1][0]
        options.append((m.start(), f"{m[2]}Q{num}"))
    if m := re.search(r"\bf?q([1-4])(?:\s+fy|\s+|[- ])\s*['’]?(20\d\d|\d\d)\b", head):
        options.append((m.start(), f"20{m[2][-2:]}Q{m[1]}"))
    if m := re.search(r"\b(?:fy|fiscal\s+)?(20\d\d)\s*q([1-4])\b", head):
        options.append((m.start(), f"{m[1]}Q{m[2]}"))
    if options:
        return min(options)[1]
    period = checkpoints.legacy_period({"what": head})
    if period or CJK.search(text):
        return period
    return checkpoints.fiscal_period({"when": head})


QA_START = re.compile(
    r"first question|next question|open (?:up )?the (?:line|call)"
    r"|questions?[- ]and[- ]answers? session|Q&A session|第一个问题|问答环节",
    re.I,
)
QA_END = re.compile(
    r"conclud|disconnect|会议结束|电话会.{0,6}结束"
    r"|\b(?:end(?:s|ing)?(?: of)?|clos(?:e|es|ing)|wrap(?:ping)? up) (?:the |our |today['’]s )?"
    r"(?:questions?[- ]and[- ]answers?|Q&A)\b"
    r"|\bno (?:further|more) questions\b",
    re.I,
)


def conference(text: str, clipped: bool) -> str:
    """Recognize an ancillary analyst session even if the API uses the main call's fiscal key."""
    opening = compact(text[:1700]).lower()
    # A newswire can put a long summary before the transcript. Check the session's
    # own introduction too, without scanning later remarks about another meeting.
    header = re.search(
        r"(?im)^[ \t]*(?:完整(?:会议纪要|电话会(?:议)?实录)|full transcript)[：:]?[ \t]*\r?\n",
        text,
    )
    introduction = compact(text[header.end() : header.end() + 240]).lower() if header else ""
    if re.search(
        r"post[- ]?earnings (?:analyst|conference|call)|analyst (?:call|session)"
        r"|follow[- ]up call|会后分析师|分析师专场|(?:财报|业绩)(?:发布)?后(?:的)?分析师电话会",
        opening[:550] + "\n" + introduction,
    ):
        return "analyst_call"
    if re.search(
        r"(?:AI|人工智能|机器|智能)(?:辅助)?翻译|译文仅供参考|电话会.{0,14}译稿"
        r"|machine[- ]translated|AI[- ](?:assisted )?translation",
        text,
        re.I,
    ):
        return "translated_call"
    if re.search(r"prepared remarks|预备讲稿|准备发言", opening) and not re.search(
        r"welcome|conference call|operator|transcript|问答", opening
    ):
        return "remarks"
    if (
        clipped
        or len(text) < 5000
        or not re.search(r"conference call|earnings call|financial (?:results|call)|电话会", opening)
    ):
        return "partial_call"
    qa = QA_START.search(text, 2000)
    end = re.search(
        r"(?:conclud(?:es|ing)|end of).{0,65}(?:call|conference|q&a)"
        r"|may (?:now )?disconnect|电话会.{0,6}结束|会议结束",
        text[-1300:],
        re.I,
    )
    if not (qa and end):
        return "partial_call"
    # A reference to Q&A in the script or an operator's invitation is not a conversation.
    # Read distinct, attributed turns, including at least one analyst question and a reply.
    asked = False
    answered = False
    for line in text[qa.start() :].splitlines():
        speaker = turn(line)
        if not speaker:
            continue
        header, content = speaker
        if re.search(r"\banalyst\b|分析师", header, re.I) and re.search(r"[?？]", content):
            asked = True
        elif asked and executive(header):
            answered = True
        if (
            answered
            and re.search(r"\boperator\b|主持人|接线员", header, re.I)
            and end[0].casefold() in content.casefold()
        ):
            return "call"
    return "partial_call"


def gaap_outlook(text: str, period: str) -> dict:
    """Only the recognized, labelled GAAP-first pair of tables. Never coerce an adjusted column.

    First column: actual quarter under GAAP, revenue in millions. Next table: GAAP guidance,
    revenue midpoint in billions. Do the subtraction in decimal percentage points.
    """
    if not re.fullmatch(r"20\d\dQ[1-4]", period):
        return {}
    text = compact(text)
    year, q = int(period[:4]), int(period[-1])
    current = f"FQ{q}-{year % 100:02}"
    nxt = f"FQ{q % 4 + 1}-{(year + int(q == 4)) % 100:02}"
    actual = re.search(
        r"Quarterly Financial Results.{0,95}?\bin millions\b.{0,70}?"
        r"(?<![-\w])GAAP\s*(?:\(1\))?\s+Non-GAAP\s*(?:\(2\))?\s*"
        + current
        + r".{0,100}?Revenue\s*\$\s*([0-9,]+)\s.{0,180}?Gross margin\s+[\d,$. ]+?"
        r"Percent of revenue\s+(\d+(?:\.\d+)?)\s*%",
        text,
        re.I,
    )
    guide = re.search(
        nxt + r"\s+GAAP\s*(?:\(1\))?\s*Outlook\s+Non-GAAP\s*(?:\(2\))?\s*Outlook\s+"
        r"Revenue\s*\$\s*([\d]+(?:\.\d+)?)\s+billion\s*(?:±|\+/-).{0,125}?"
        r"Gross margin\s+(?:Approximately\s+)?(\d+(?:\.\d+)?)\s*%",
        text,
        re.I,
    )
    if not actual or not guide or guide.start() <= actual.end():
        return {}
    revenue = Decimal(actual[1].replace(",", ""))
    forecast = Decimal(guide[1]) * 1000
    margin, mid = Decimal(actual[2]), Decimal(guide[2])
    if not (revenue > 0 and forecast > 0 and 0 <= margin <= 100 and 0 <= mid <= 100):
        return {}
    return {
        "actual_period": period,
        "guidance_period": f"{year + int(q == 4)}Q{q % 4 + 1}",
        "actual_gaap_margin_pct": float(margin),
        "guidance_gaap_margin_mid_pct": float(mid),
        "margin_change_pp": float(mid - margin),
        "actual_revenue_usd_millions": float(revenue),
        "guidance_revenue_mid_usd_millions": float(forecast),
        "revenue_mid_grew": forecast > revenue,
    }


def core_monthly(kind: str, text: str) -> float | None:
    """First published core month-on-month move. No fallback to headline or annual inflation."""
    text = compact(text[:16000])
    phrase = (
        r"from the preceding month,.{0,200}?excluding food and energy, the PCE price index (?:also )?"
        if kind == "pce"
        else r"the index for all items less food and energy "
    )
    match = re.search(
        phrase + r"(increased|rose|declined|decreased|fell|was unchanged|was flat|did not change)"
        r"(?:\s+(\d+\.\d+)\s+percent)?",
        text,
        re.I,
    )
    if not match or re.search(
        r"12[ -]months?|year ago|over the year|annual",
        text[match.end() : match.end() + 80].split(".", 1)[0],
        re.I,
    ):
        return None
    action = match[1].lower()
    if not match[2]:
        return 0.0 if action in {"was unchanged", "was flat", "did not change"} else None
    return float(match[2]) * (-1 if action in ("declined", "decreased", "fell") else 1)


def cpi_changes(text: str) -> dict:
    """BLS table A. Seven seasonally adjusted monthly columns followed by twelve-month change."""
    text = compact(text[:16000])
    header = re.search(
        r"percent changes in CPI for all urban consumers \(CPI-U\).{0,60}?"
        r"seasonally adjusted changes from preceding month.{0,30}12-mos\. ended",
        text,
        re.I,
    )
    if not header:
        return {}
    section = text[header.end() : header.end() + 4300]
    changes = {}
    for key, name in (("headline", "All items"), ("core", "All items less food and energy")):
        row = re.search(rf"\| {name} ((?:\| [-+]?\d+\.\d+ ){{8}})\| [a-zA-Z]", section, re.I)
        if not row:
            return {}
        values = row[1].split("|")
        changes[f"{key}_mom"] = float(values[-2])
        changes[f"{key}_yoy"] = float(values[-1])
    return changes


def inflation_field(kind: str, title: str) -> str:
    """Match a named data series. An unspecified horizon cannot stand for either month or year."""
    if not re.search(
        r"CPI|consumer price|消费(?:者)?物价|居民消费价格"
        if kind == "cpi"
        else r"PCE|personal consumption|个人消费支出",
        title,
        re.I,
    ):
        return ""
    if re.search(
        "预览|预测调查|修正|终值|服务业|住房|通胀预期|trimmed|median|revised|shelter|ex-housing", title, re.I
    ):
        return ""
    month = bool(re.search(r"月率|环比|m/m|mom|monthly", title, re.I))
    year = bool(re.search(r"年率|同比|y/y|yoy|annual", title, re.I))
    if month == year:
        return ""
    core = bool(re.search("核心|core|less food and energy|ex(?:cluding)? food and energy", title, re.I))
    if kind == "pce" and not (core and month):
        return ""
    return ("core" if core else "headline") + ("_mom" if month else "_yoy")


def compare_inflation(kind: str, changes: dict, prior: list[dict]) -> dict:
    comparisons = {}
    for metric, actual in changes.items():
        forecasts = set()
        for item in prior:
            if inflation_field(kind, item.get("title", "")) != metric:
                continue
            percent = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)\s*[%％]", str(item.get("consensus") or "").strip())
            if percent:
                forecasts.add(Decimal(percent[1]))
        if len(forecasts) == 1:
            forecast = forecasts.pop()
            comparisons[metric] = {
                "actual_pct": actual,
                "forecast_pct": float(forecast),
                "difference_pp": float(Decimal(str(actual)) - forecast),
            }
    return comparisons


def target_range(text: str) -> list[int]:
    """Read a decision in the statement, including 3-3/4 and 4 1/4, as integer basis points."""
    rate = r"(?:\d{1,2}[- ])?[123]/4|\d{1,2}(?:\.\d{1,2})?"
    match = re.search(
        r"(?:committee (?:has )?decided to |committee (?:will )?)(?:raise|lower|maintain|keep) "
        r"the target range for the federal funds rate (?:by [\d./ -]+ percentage points? )?"
        rf"(?:to|at) ({rate}) to ({rate}) percent",
        compact(text).replace("‑", "-").replace("–", "-"),
        re.I,
    )
    if not match:
        return []

    def bps(value: str) -> int:
        if "/" not in value:
            return int(Decimal(value) * 100)
        pieces = re.split(r"[- ]", value)
        return (int(pieces[0]) * 100 if len(pieces) == 2 else 0) + 25 * int(pieces[-1][0])

    low, high = bps(match[1]), bps(match[2])
    return [low, high] if 0 <= low < high <= 3000 else []


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


EXECUTIVE = re.compile(
    r"\b(?:CEO|CFO|COO|CTO|president|chief (?:\w+ ){1,4}officer|EVP|SVP|VP|"
    r"vice president|executive officer|management)\b|首席|总裁|财务长",
    re.I,
)
OUTSIDE = re.compile(r"analyst|research (?:director|associate)|operator|分析师|主持人|[?？]", re.I)
NON_UP = (
    r"\b(?:flat|unchanged|stable|declin\w*|lower|fell|down|decreas\w*|fall\w*)\b|持平|走平|下降|下滑|下行"
)
DOWN = r"\b(?:declin\w*|lower|fell|down|decreas\w*|fall\w*)\b|下降|下滑|下行"
NON_DOWN = (
    r"\b(?:flat|unchanged|stable|higher|up|rise[sn]?|rose|rising|increas\w*|grow\w*)\b"
    r"|持平|走平|上升|上涨|增长"
)
UNCERTAIN = (
    r"uncertai\w*|can(?:not|'t) (?:provide|predict|forecast)|too early|no visibility"
    r"|diverg\w*|无法|不确定|分化|尚不能"
)
ASP = r"\bASPs?\b|average (?:selling|sales) prices?|平均售[价價]"
BITS = r"bit (?:shipments?|volume|sales)|shipments? (?:in|of) bits|比特.{0,10}出货|出货.{0,10}比特"
OUTLOOK = r"(?:next|coming|upcoming) (?:fiscal )?quarter|下(?:一|个)?(?:财季|季|季度)"


def turn(line: str) -> tuple[str, str] | None:
    parts = re.match(r"^\s*([^\n:：]{1,195})[:：]\s*(.+)$", line)
    if not parts or re.search(
        r"\b(?:analyst|operator|CEO|CFO|president)\b[^:：\n]{0,24}[:：]|(?:分析师|主持人)[:：]",
        parts[2],
        re.I,
    ):
        return None
    return (parts[1], parts[2])


def executive(header: str) -> bool:
    return bool(EXECUTIVE.search(header) and not OUTSIDE.search(header))


def management(doc: dict, quote: str, *, in_qa: bool = False) -> bool:
    """Keep only issuer statements or a single, positively identified management turn.

    A question, a second speaker on the same line, or an unattributed transcript excerpt
    never establishes a management forecast. The document's title is not evidence.
    """
    if OUTSIDE.search(quote):
        return False
    if in_qa and (doc["kind"] != "call" or doc["clipped"]):
        return False
    if doc["kind"] in ("release", "remarks", "presentation"):
        return not doc["clipped"]
    if doc["kind"] not in ("call", "partial_call"):
        return False
    matches, asked = [], False
    text = doc["text"]
    if in_qa:
        opening = QA_START.search(text, 2000)
        if not opening:
            return False
        text = text[opening.start() :]
    for line in text.splitlines():
        if in_qa:
            speaker = turn(line)
            if not speaker:
                continue
            header, content = speaker
            if re.search(r"\banalyst\b|分析师", header, re.I) and re.search(r"[?？]", content):
                asked = True
            if re.search(r"\boperator\b|主持人|接线员", header, re.I) and QA_END.search(content):
                break
            if not asked:
                continue
        if quote not in compact(line):
            continue
        speaker = turn(line)
        matches.append(bool(speaker and executive(speaker[0]) and quote in compact(speaker[1])))
    return bool(matches) and all(matches)


def issuer_sentences(documents: list[dict], limited: bool) -> list[str]:
    """Read beyond the cited fragment, including qualifying words and counterevidence."""
    sentences = []
    for doc in documents:
        if doc["clipped"] or (limited and doc["kind"] not in {"release", "call"}):
            continue
        if doc["kind"] in {"release", "remarks", "presentation"}:
            bodies = [doc["text"]]
        elif doc["kind"] == "call":
            bodies = [s[1] for line in doc["text"].splitlines() if (s := turn(line)) and executive(s[0])]
        else:
            continue
        for body in bodies:
            for sentence in re.split(r"(?<=[.?!。！？；;])\s+|(?<=[。！？；])", compact(body)):
                if re.search("DRAM|HBM|NAND", sentence, re.I) and not OUTSIDE.search(sentence):
                    sentences.append(sentence)
    return sentences


# Names, units and the predicate have to belong together. A move in an unrelated metric
# later in the sentence is not evidence. Avoid open-ended wildcards across clauses.
LINK = (
    r"(?:\s+(?:will|to|are|is|have|has|be|been|both|remain|remains|remained|expected|projected|"
    r"forecast|sequentially|roughly|about|broadly|slightly|largely|relatively|essentially|"
    r"modestly|next quarter|quarter[- ]over[- ]quarter)){0,6}\s*"
    r"(?:预计|将|保持|会|环比|基本|小幅|已){0,4}"
)
PAST = r"\b(?:last|previous|prior) (?:fiscal )?(?:quarter|year)\b|上(?:一|个)?(?:财季|季|年)|此前"
HYPOTHETICAL = (
    r"\b(?:not|never|if|unless|unlikely|industry|peers|could|might|would|hypothetical|assuming)\b"
    r"|并未|没有|假如|如果|假设|未必|并非|行业|同业"
)
CONTRACT = r"contract(?:ual)?\s+pric(?:e|es|ing)|合约价格?"
MEMORY = r"DRAM|HBM(?:\d\w*)?"


def in_context(s: str, sentences: list[str]) -> bool:
    return any(
        (s in line or line in s) and not re.search(PAST + "|" + HYPOTHETICAL, line, re.I)
        for line in sentences
    )


def price_guard(
    point: dict, answer: str, readings: dict, statements: list[str], complete: bool, sentences: list[str]
) -> str:
    """Check the plan's own GAAP thresholds, including strict endpoints, when it states them."""
    first, *rest = point["outcomes"]
    decline = re.search(
        r"(?:低|下降|下滑)(?:严格)?超过\s*(\d+(?:\.\d+)?)\s*个?百分点", first.get("evidence", "")
    )
    rise = (
        re.search(r"(?:上升|提高|高出)超过\s*(\d+(?:\.\d+)?)\s*个?百分点", rest[-1].get("evidence", ""))
        if rest
        else None
    )
    values = readings.get("gaap") or {}
    movement = values.get("margin_change_pp")
    contract_subject = (
        rf"(?:(?:{MEMORY})\s*(?:的|product\s+)?(?:{CONTRACT})"
        rf"|(?:{CONTRACT})\s+(?:for|of)\s+(?:our\s+)?(?:{MEMORY}))"
    )
    forward_only = bool(
        re.search(
            r"未来|今后|后续|下(?:一|个)?财?季|\b(?:next|coming|future|forward)\b",
            first.get("evidence", ""),
            re.I,
        )
    )
    future = (
        r"\b(?:will|expect(?:s|ed)?|project(?:s|ed)?|forecast(?:s)?|next|going forward|future)\b"
        r"|预计|将|未来|今后|下一?财?季"
    )
    weak_words = any(
        re.search(contract_subject + LINK + rf"(?:{NON_UP})", q, re.I)
        and (
            not forward_only
            or (
                re.search(future, q, re.I)
                and not re.search(
                    r"\b(?:fell|declined|decreased|was|were|had)\b|已(?:经)?(?:下降|下滑|下行|持平|走平)",
                    q,
                    re.I,
                )
            )
        )
        and not re.search(PAST + "|" + HYPOTHETICAL + "|NAND", q, re.I)
        and in_context(q, sentences)
        for q in statements
    )
    weak_numbers = movement is not None and decline and movement < -float(decline[1])
    if answer == first["key"]:
        if not (weak_numbers or weak_words):
            return wording.say("缺少合约价格走弱的直接陈述或可核算的下行指引")
    else:
        if not values or not complete:
            return wording.say("还不能用完整材料排除合约价格转弱")
        conflict = any(
            re.search(MEMORY, s, re.I) and re.search(CONTRACT, s, re.I) and re.search(NON_UP, s, re.I)
            for s in sentences
        )
        if weak_numbers or weak_words or conflict:
            return wording.say("GAAP 指引或合约价格与所选结果矛盾")
        if len(rest) == 1 and not decline and answer == rest[0]["key"]:
            # A replacement written after the release can fix the two reported figures
            # and ask only whether a pricing statement disqualifies that already known band.
            need = re.sub(r"\s+", "", rest[0].get("evidence", ""))
            band = re.search(r"(?:正负|±)(\d+(?:\.\d+)?)个?百分点(?:以内|之内|内)", need)
            stated = re.search(
                r"GAAP(?:实际)?毛利率(?:为|约)?(\d+(?:\.\d+)?)%[、,，].{0,16}?指引(?:中点)?(?:约为?|为)?(\d+(?:\.\d+)?)%",
                need,
            )
            if (
                band
                and stated
                and forward_only
                and re.search(r"排除.{0,28}合约价", need)
                and Decimal(stated[1]) == Decimal(str(values["actual_gaap_margin_pct"]))
                and Decimal(stated[2]) == Decimal(str(values["guidance_gaap_margin_mid_pct"]))
                and abs(Decimal(str(movement))) <= Decimal(band[1])
            ):
                return ""
        if len(rest) == 1 and decline and answer == rest[0]["key"]:
            bound = re.search(r"下降不超过\s*(\d+(?:\.\d+)?)\s*个?百分点", rest[0].get("evidence", ""))
            if bound and Decimal(bound[1]) == Decimal(decline[1]):
                return ""
        if (
            not decline
            or not rise
            or len(rest) != 2
            or "营收" not in rest[-1].get("evidence", "")
            or not re.search("高于|超过", rest[-1].get("evidence", "").split("营收", 1)[-1])
        ):
            return wording.say("无法核对各档的毛利率和营收条件")
        high = movement > float(rise[1]) and values["revenue_mid_grew"]
        if answer != rest[int(high)]["key"]:
            return wording.say("所选结果与毛利率及营收指引的计算结果不符")
    return ""


def paired_shipments(sentence: str, period: str) -> dict | None:
    """Bind two explicit product predicates to one metric, inside a single sentence.

    An intervening noun, qualification, different horizon or change of speaker makes
    the antecedent of "them" unsafe. Never carry a comparison basis across the join.
    """
    if not re.fullmatch(r"20\d\dQ[1-4]", period) or not re.search("NAND", sentence, re.I):
        return None
    quarter = int(period[-1]) % 4 + 1
    year = int(period[:4]) + int(quarter == 1)
    horizon = (
        rf"(?:next (?:fiscal )?quarter|(?:fiscal Q{quarter}|FQ{quarter}|"
        rf"{NUMBERS[quarter - 1]} fiscal quarter)(?: (?:of )?(?:FY|fiscal )?{year})?)"
    )
    # Only neutral introductory words are optional. No free text between predicates.
    aside = r"(?:, (?:maybe )?(?:just )?(?:one|some) (?:more|other|additional) (?:point|detail))?"
    forecast = r"we (?:do )?(?:expect|project|anticipate) "
    bits = r"(?:our )?bit shipments"
    direction = r" to be (up|down|flat)( sequentially| quarter[- ]over[- ]quarter)? in (NAND|DRAM)"
    match = re.fullmatch(
        rf"(?:in|for) (?:the )?{horizon}{aside},? {forecast}{bits}{direction},? "
        rf"(?:and|but|while) {forecast}(?:them|{bits}){direction}\.?",
        sentence,
        re.I,
    )
    if not match:
        return None
    first, second = match[3].upper(), match[6].upper()
    sequential = [name for name, basis in ((first, match[2]), (second, match[5])) if basis]
    if first == second or "NAND" not in sequential:
        return None
    return {
        "period": f"{year}Q{quarter}",
        "metric": "bit_shipments",
        "directions": {first: match[1].lower(), second: match[4].lower()},
        "sequential": sequential,
    }


def shipment_answers(documents: list[dict], period: str) -> list[dict]:
    """Record the source of each parsed forecast, never the transcript body."""
    facts = []
    for doc in documents:
        if doc["kind"] != "call" or doc["clipped"]:
            continue
        for sentence in dict.fromkeys(issuer_sentences([doc], True)):
            fact = paired_shipments(sentence, period)
            if not fact or not management(doc, sentence, in_qa=True):
                continue
            speakers = {
                t[0] for line in doc["text"].splitlines() if (t := turn(line)) and sentence in compact(t[1])
            }
            if len(speakers) == 1:
                facts.append(
                    dict(fact, ref=doc["ref"], speaker=speakers.pop(), sentence_sha256=digest(sentence))
                )
    return facts


def _sequential_decline(text: str, *, forecast: bool = False) -> bool:
    horizon = r"(?:next|coming|upcoming) (?:fiscal )?quarter"
    volume = r"(?:our )?NAND (?:bit shipments?|bit volume|shipments? (?:measured )?in bits)"
    direction = (
        r"(?:(?:will|to|is expected to|are expected to) )?"
        r"(?:declines?|falls?|drops?|decreases?|(?:be |is |are )?(?:down|lower)) "
        r"(?:sequentially|quarter[- ](?:over|on)[- ]quarter|qoq|q/q)"
    )
    if forecast:
        # A disjunction in the source does not establish a fall in either metric.
        metric = volume
    else:
        price = rf"NAND (?:{ASP}|prices?)"
        metric = rf"(?:(?:either )?{price}(?: {direction})?,? or )?{volume}"
    claim = rf"(?:(?:we expect|management expects|management forecasts) )?{metric} {direction}"
    return bool(
        re.fullmatch(
            rf"(?:(?:(?:in|for) (?:the )?)?{horizon},? {claim}|{claim} (?:in (?:the )?)?{horizon})\.?",
            compact(text),
            re.I,
        )
    )


def independent_volume_decline(need: str) -> bool:
    """Only a stand-alone fall, or an explicit alternative to a fall in price.

    Do not satisfy a magnitude, joint or more complex test with a direction alone.
    """
    if not CJK.search(need):
        return _sequential_decline(need)
    rule = re.sub(r"\s+", "", need)
    volume = r"NAND(?:按)?比特(?:计(?:算)?)?的?出货量?环比下降"
    price = r"NAND(?:平均)?(?:售价|价格)环比下降[，,]?或(?:者)?"
    horizon = r"下(?:一)?财?季(?:度)?"
    if re.search(r"且|同时|必须|除非|并非|没|未|不|假设|如果|无|否认|排除|同比", rule):
        return False
    return bool(
        re.fullmatch(
            rf"(?:[^。；;，,]{{0,50}}(?:预计|预期|指引))?{horizon}(?:{price}(?:{horizon})?)?{volume}"
            r"(?:[，,；;]任一(?:项)?成立(?:即归此项)?)?[。.]*",
            rule,
        )
    )


def nand_guard(
    point: dict,
    answer: str,
    statements: list[tuple[dict, str]],
    period: str,
    sentences: list[str],
    pairs: list[dict],
) -> str:
    """Require forward company guidance for the metric named by the plan."""
    future = OUTLOOK
    if period:
        nxt = int(period[-1]) % 4 + 1
        future += (
            rf"|\b(?:F?Q{nxt}|{NUMBERS[nxt - 1]} (?:fiscal )?quarter)\b|第?[{nxt}{'一二三四'[nxt - 1]}]财?季"
        )
    unrelated = (
        rf"{HYPOTHETICAL}|{PAST}|year.over.year|calendar year|year.on.year|同比|全年|DRAM|HBM"
        r"|this quarter|本(?:财)?季|last year|sequentially last"
    )

    def next_quarter(q: str) -> bool:
        return bool(
            re.search("NAND", q, re.I) and re.search(future, q, re.I) and not re.search(unrelated, q, re.I)
        )

    forecasts = [
        q
        for _, q in statements
        if next_quarter(q) and any(next_quarter(s) and (q in s or s in q) for s in sentences)
    ]
    if not forecasts and not pairs:
        return wording.say("没有管理层对下一季度 NAND 的直接指引")

    def says(q: str, metric: str, direction: str) -> bool:
        category = r"(?:NAND(?:\s+flash)?\s*(?:的)?\s*|NAND\s+(?:memory|product)\s+)"
        directly = rf"{category}(?:{metric}){LINK}(?:{direction})"
        together = (
            rf"{category}(?:(?:{ASP})\s+and\s+(?:{BITS})|(?:{BITS})\s+and\s+(?:{ASP})){LINK}(?:{direction})"
        )
        return bool(re.search(directly + "|" + together, q, re.I))

    outcome = next(o for o in point["outcomes"] if o["key"] == answer)
    need = outcome.get("evidence", "")
    paired = {p["directions"]["NAND"] for p in pairs}
    if paired:
        # Include unquoted counterevidence. A fragment ending with "in NAND" cannot
        # establish whose shipments, which quarter or what "them" refers to.
        if len(paired) != 1 or any(
            next_quarter(s) and says(s, BITS, NON_DOWN if "down" in paired else DOWN) for s in sentences
        ):
            return wording.say("管理层对下一季度 NAND 比特出货量的指引相互矛盾")
        by_hash = {p["sentence_sha256"]: p["ref"] for p in pairs}
        cited_pair = any(
            (ref := by_hash.get(digest(s)))
            and any(
                ref == doc["ref"] and s.rstrip(".") in q and management(doc, q, in_qa=True)
                for doc, q in statements
            )
            for s in sentences
        )
    else:
        cited_pair = False
    decline = "down" in paired or any(
        next_quarter(s) and re.search(ASP + "|" + BITS, s, re.I) and re.search(DOWN, s, re.I)
        for s in sentences
    )
    if re.search("尚不能确定|不确定|走势分化|无法判断", need):
        if decline or not any(
            says(q, rf"{ASP}|{BITS}|prices?|pricing|shipments?|volume|价格|出货量?", UNCERTAIN)
            or re.search(
                r"(?:cannot forecast|无法预测).{0,18}NAND.{0,8}(?:pric|ASP|shipments|价格|出货)", q, re.I
            )
            for q in forecasts
        ):
            return wording.say("未核实管理层对 NAND 价格或出货方向不确定的明确表态")
    elif re.search(r"(?:售价|价格).{0,25}(?:并|且).{0,24}出货", need):
        price_ok = any(says(q, ASP, NON_DOWN) for q in forecasts)
        bits_ok = (cited_pair and "down" not in paired) or any(says(q, BITS, NON_DOWN) for q in forecasts)
        if decline or re.search(r"(?<!不)下降", need) or not (price_ok and bits_ok):
            return wording.say("没有同时核实 NAND 平均售价和按比特计的出货方向")
    elif checkpoints.english(point) and independent_volume_decline(need):
        if any(
            next_quarter(s) and re.search(r"\bbits?\b", s, re.I) and re.search(NON_DOWN, s, re.I)
            for s in sentences
        ):
            return wording.say("管理层对下一季度 NAND 比特出货量的指引相互矛盾")
        if cited_pair and "down" in paired:
            return ""
        if not any(
            _sequential_decline(s, forecast=True) and any(s.rstrip(".") in q for q in forecasts)
            for s in sentences
        ):
            return wording.say("未核实 NAND 平均售价或按比特计的出货量环比下降")
    elif "下降" in need:
        if cited_pair and "down" in paired and independent_volume_decline(need):
            return ""
        if not any(says(q, ASP, DOWN) or says(q, BITS, DOWN) for q in forecasts):
            return wording.say("未核实 NAND 平均售价或按比特计的出货量环比下降")
    else:
        return wording.say("没有管理层对下一季度 NAND 的直接指引")
    return ""


@dataclass
class Bundle:
    issuer: str
    period: str = ""
    documents: list[dict] = field(default_factory=list)
    readings: dict = field(default_factory=dict)
    gaps: list[str] = field(default_factory=list)
    period_end: str = ""
    source_timeout: bool = False  # scheduling only, not part of the evidence fingerprint
    closing_stop: dict | None = None  # a subsequent action check, never disclosure evidence

    def document_period(self, text: str) -> str:
        """A quarter-end date can identify a non-calendar fiscal quarter only with an SEC match."""
        ordinal = report_period(text)
        if self.period and self.period_end:
            end = date.fromisoformat(self.period_end)
            when = re.search(r"\bquarter ended\s+([A-Za-z]+\s+\d{1,2},\s+20\d\d)", compact(text[:1200]), re.I)
            if when:
                if when[1].lower() != f"{end:%B} {end.day}, {end.year}".lower():
                    return ""
                return ordinal or self.period
        return ordinal

    def add(self, kind: str, source: str, text: str, *, clipped: bool = False, **meta) -> None:
        if not text or not text.strip():
            return
        text = text.strip()
        key = digest(text)
        if kind in {
            "call",
            "release",
            "presentation",
            "partial_call",
            "analyst_call",
            "translated_call",
            "remarks",
        }:
            quarter = self.document_period((meta.get("title") or "") + " " + text)
            if self.period and quarter and quarter != self.period:
                return
            if not quarter and kind in {"call", "release"}:
                kind = "partial_call" if kind == "call" else "article"
            meta["reported_period"] = quarter
        self.documents.append(
            {"kind": kind, "source": source, "clipped": clipped, "text": text, "sha256": key, **meta}
        )

    def select_period(self) -> None:
        """Prefer dated original filings over reprints. Never depend on HTTP completion order."""
        self.documents.sort(
            key=lambda d: (
                ORDER.index(d["kind"]) if d["kind"] in ORDER else len(ORDER),
                d["clipped"],
                d["source"] != "SEC EDGAR",
                d["source"] != "Investor Relations",
                -len(d["text"]),
                d["source"],
                d["sha256"],
                d.get("url", ""),
                d.get("news_id", 0),
            )
        )
        if not self.period:
            self.period = next(
                (
                    d["reported_period"]
                    for d in self.documents
                    if d["kind"] == "release" and d.get("reported_period")
                ),
                "",
            )
        if self.period:
            self.documents = [
                d for d in self.documents if d.get("reported_period") in (self.period, "", None)
            ]

    def finish(self, point: dict) -> None:
        self.select_period()
        keep = []
        left = DOCUMENT_BUDGET
        for doc in self.documents:
            if left < 500:
                break
            k = doc["kind"]
            if any(d["sha256"] == doc["sha256"] for d in keep):
                continue
            if k in ("call", "release") and any(d["kind"] == k and not d["clipped"] for d in keep):
                continue
            if len(doc["text"]) > left:
                doc["text"] = doc["text"][:left]
                doc["clipped"] = True
                if k == "call":
                    doc["kind"] = "partial_call"
            doc["visible_sha256"] = digest(doc["text"])
            doc["visible_chars"] = len(doc["text"])
            doc["ref"] = f"D{len(keep) + 1}"
            left -= len(doc["text"])
            keep.append(doc)
            if k == "release" and (values := gaap_outlook(doc["text"], self.period)):
                self.readings["gaap"] = {**values, "ref": doc["ref"]}
            if k in ("pce", "cpi") and (actual := core_monthly(k, doc["text"])) is not None:
                self.readings["core_mom_pct"] = {"actual": actual, "ref": doc["ref"]}
            if k in ("cpi", "pce"):
                series = cpi_changes(doc["text"]) if k == "cpi" else {}
                core = self.readings.get("core_mom_pct", {}).get("actual")
                if core is not None:
                    if series and core != series["core_mom"]:
                        self.readings.pop("core_mom_pct", None)
                        self.gaps.append(wording.say("核心月率与发布表不一致"))
                        continue
                    series["core_mom"] = core
                if series:
                    self.readings["inflation_pct"] = series
                    diffs = compare_inflation(k, series, self.readings.get("prior_consensus", []))
                    if diffs:
                        self.readings["inflation_comparison"] = diffs
            if k in ("fed", "previous_statement") and (rates := target_range(doc["text"])):
                self.readings.setdefault("fed_rates_bp", {})[k] = rates
        fed = self.readings.get("fed_rates_bp", {})
        if "fed" in fed and "previous_statement" in fed:
            shifts = {new - old for new, old in zip(fed["fed"], fed["previous_statement"], strict=True)}
            if len(shifts) == 1:
                fed["change"] = shifts.pop()
        self.documents = keep
        kind = checkpoints.kind(point)
        if kind == "earnings":
            criteria = checkpoints.criteria(point)
            if _nand_shipments(criteria):
                self.readings.pop("product_guidance", None)
                if facts := shipment_answers(self.documents, self.period):
                    self.readings["product_guidance"] = facts
            if not self.complete("release"):
                self.gaps.append(wording.say("未取得完整的当季业绩稿"))
            if re.search(
                r"电话会|问答|Q&A|(?:earnings|results|conference|main) call",
                checkpoints.criteria(point),
                re.I,
            ) and not self.complete("call"):
                self.gaps.append(wording.say("未取得含问答及结束语的主场电话会全文"))
                if self.complete("translated_call"):
                    self.gaps.append(wording.say("已取得电话会译稿，仍需核对主场原文"))
            if self._missing_remarks(criteria):
                self.gaps.append(wording.say("尚未取得当季电话会预备讲稿"))
        if kind == "flows" and not self.readings.get("fund_flows"):
            self.gaps.append(wording.say("缺少同一基金相邻两个交易日的完整净申赎"))
        if checkpoints.closing(point) and not self.readings.get("official_close"):
            self.gaps.append(wording.say("尚无指定交易日的正式收盘价"))
        if kind == "court" and not self.complete("order"):
            self.gaps.append(wording.say("未读到案号相符的公开裁定原文"))
        if kind in ("news", "") and not self.complete("report"):
            self.gaps.append(wording.say("尚未取得与该公司相符的新闻正文。"))
        self.gaps = list(dict.fromkeys(self.gaps))

    def missing_publication(self, point: dict) -> str:
        """A timing instruction may require both originals before *any* branch can be read.

        A scheduled call alone is not such a requirement. Keep disjunctions and individual
        outcome criteria separate, since one of those may already be established.
        """
        if checkpoints.kind(point) != "earnings":
            return ""
        when = re.sub(r"\s+", "", point.get("when") or "")
        together = re.search(
            r"(?:财报|业绩(?:公告|稿)|财报稿|新闻稿)(?:、(?:下一季度|下季)?指引)?"
            r"[、及和与](?:并)?(?:完整|开完)?电话会(?:完整)?(?:材料|问答|全文)?(?:到齐|齐全|齐备|为准|后)"
            r"|核[对实]完整(?:业绩稿|财报稿|新闻稿)[、及和与](?:完整)?电话会(?:问答|全文)"
            r"|\bafterboth(?:the)?(?:earnings)?releaseand(?:the)?(?:earnings)?call\b",
            when,
            re.I,
        )
        if not together and not re.search(
            r"\b(?:after|once|wait for|require[sd]?) (?:both )?(?:the )?(?:full |complete )?"
            r"(?:(?:earnings|results|press) )?release and (?:the )?(?:full |complete )?"
            r"(?:(?:main|earnings|results|conference) ){0,2}call\b",
            compact(point.get("when") or ""),
            re.I,
        ):
            return ""
        if not (self.complete("release") and self.complete("call")):
            return wording.say("必须先核对完整业绩稿和主场电话会问答")
        return ""

    def _missing_remarks(self, text: str) -> bool:
        """A complete main transcript includes the opening remarks, but not a separate script."""
        return not self.complete("remarks") and (
            "预备讲稿" in text or bool(_REMARKS.search(text) and not self.complete("call"))
        )

    def complete(self, kind: str) -> bool:
        return any(d["kind"] == kind and not d["clipped"] for d in self.documents)

    def provenance(self) -> dict:
        return {
            "issuer": self.issuer,
            "fiscal_period": self.period,
            "documents": [{k: v for k, v in doc.items() if k != "text"} for doc in self.documents],
            "readings": self.readings,
            "gaps": self.gaps,
        }

    def fingerprint(self) -> str:
        # Time, repeated outages, market moves and headline churn are not new disclosure evidence.
        def identity(doc):
            key = (doc["kind"], doc["sha256"], doc["clipped"])
            if doc.get("third_party"):
                return (*key, doc["source"], doc["url"], doc["day"], doc["release_day"])
            return key

        return digest(
            [
                self.issuer,
                self.period,
                [identity(d) for d in self.documents if d["kind"] != "article"],
                self.readings,
            ]
        )

    def verified(self, proof: list[dict]) -> list[dict]:
        docs = {d["ref"]: d for d in self.documents}
        found = []
        for q in proof:
            doc = docs.get(q["ref"])
            quote = compact(q["quote"])
            if not doc or not 8 <= len(quote) <= 400:
                continue
            item = {"ref": q["ref"], "quote": quote}
            if doc.get("third_party"):
                # Header punctuation is ours. Require an identifiable, verbatim answer,
                # never copied across two turns or taken from the moderator or an analyst.
                if not management(doc, quote, in_qa=True):
                    continue
                speakers = {t[0] for line in doc["text"].splitlines() if (t := turn(line)) and quote in t[1]}
                if len(speakers) != 1:
                    continue
                item["speaker"] = speakers.pop()
            elif quote not in compact(doc["text"]):
                continue
            found.append(item)
            if len(found) == 6:
                break
        return found

    def supported(self, point: dict, answer: str, proof: list[dict]) -> str:
        """A model cannot waive missing mandatory texts or use an analyst's question as management."""
        if absent := self.missing_publication(point):
            return absent
        kind = checkpoints.kind(point)
        text = checkpoints.criteria(point)
        cited = []
        for item in proof:
            quote = compact(item["quote"])
            doc = next((d for d in self.documents if d["ref"] == item["ref"]), None)
            if doc and len(quote) >= 8 and quote in compact(doc["text"]):
                cited.append((doc, quote))
        if kind in ("pce", "cpi", "jobs", "fed", "minutes"):
            if not any(d["kind"] == kind for d, _ in cited):
                return wording.say("缺少对应的官方发布原文引证")
            if (
                kind == "jobs"
                and checkpoints.FUND_STRUCTURE.search(text)
                and not any(
                    d["kind"] == "filing"
                    and d.get("source") == "SEC EDGAR"
                    and d.get("form") in {"497", "497K", "485BPOS", "N-1A"}
                    and self.issuer in d["text"].upper()
                    for d, _ in cited
                )
            ):
                return wording.say("就业数据不能证明基金结构，尚缺对应基金的最新披露引证。")
            if _CONSENSUS.search(text) and not self.readings.get("prior_consensus"):
                return wording.say("未保存发布前同口径的一致预期")
            if re.search(r"点阵图|\bdot plot\b", text, re.I):
                previous = re.search(
                    r"此前|上次|前次|上期|上个季度|去年|上月|[0-9]+月点阵图|"
                    r"\b(?:prior|previous|last quarter|last year)\b",
                    text,
                    re.I,
                )
                if not self.complete("previous_projections" if previous else "projections"):
                    return wording.say("缺少经济预测原表")
            if kind == "fed" and re.search(
                r"基点|目标区间|加息|降息|\b(?:bps?|basis points?|target range|rate (?:cuts?|hikes?))\b",
                text,
                re.I,
            ):
                if "change" not in self.readings.get("fed_rates_bp", {}):
                    return wording.say("缺少相邻两次声明可核对的目标利率区间")
            if (
                kind in ("cpi", "pce")
                and re.search(r"核心|\bcore\b", text, re.I)
                and re.search(
                    r"环比|月率|月涨幅|\b(?:m/m|mom|monthly|month[- ](?:over|on)[- ]month)\b", text, re.I
                )
            ):
                if "core_mom" not in self.readings.get("inflation_pct", {}):
                    return wording.say("缺少官方核心月率")
                if _CONSENSUS.search(text):
                    fields = {"core_mom"}
                    if (
                        kind == "cpi"
                        and re.search(r"总体|\bheadline\b", text, re.I)
                        and re.search(r"同比|\b(?:y/y|yoy|year[- ](?:over|on)[- ]year)\b", text, re.I)
                    ):
                        fields.update({"headline_mom", "headline_yoy", "core_yoy"})
                    if not fields.issubset(self.readings.get("inflation_comparison", {})):
                        return wording.say("未保存发布前同口径的一致预期")
        if kind == "court" and not any(
            d["kind"] == "order"
            and re.search(
                r"\b(?:ordered|granted|denied|granting|denying|enjoined|stayed|dismissed)\b", q, re.I
            )
            for d, q in cited
        ):
            return wording.say("没有可核对的裁定原文")
        if kind in ("news", "") and not any(d["kind"] == "report" and not d["clipped"] for d, _ in cited):
            return wording.say("尚无能在完整新闻正文中定位的引证。")
        if kind == "news" and re.search(
            r"两家|两个独立|两份独立|多家媒体|至少两方|two independent|multiple independent"
            r"|\b(?:two|2|multiple) (?:separate |distinct |different "
            r")?(?:publishers|news outlets|reports|sources)\b",
            text,
            re.I,
        ):
            reports = {
                d["sha256"]: compact(d.get("publisher") or "").casefold()
                for d, _ in cited
                if d["kind"] == "report" and not d["clipped"]
            }
            if len(set(reports.values()) - {"", "unknown"}) < 2:
                return wording.say("尚缺来自不同发布者的两份完整、可定位的报道引证。")
        if kind == "flows":
            evidence = next(o.get("evidence", "") for o in point["outcomes"] if o["key"] == answer)
            flows = self.readings.get("fund_flows")
            closing = (self.readings.get("official_close") or {}).get("price")
            fallback = re.search(r"或者.{0,17}收盘(?:价)?不高于\s*(\d+(?:\.\d+)?)\s*美元", evidence)
            if not flows and not (fallback and closing and closing <= float(fallback[1])):
                return wording.say("未能核对两个相邻交易日的单基金净申赎")
            above = re.search(r"收盘(?:价)?高于\s*(\d+(?:\.\d+)?)\s*美元", evidence)
            if not above:
                above = re.search(
                    r"\b(?:closes?|closing price)(?: is)? (?:above|over|>) (?:\$|USD )?(\d+(?:\.\d+)?)"
                    r"(?![\d%]|\.\d)",
                    evidence,
                    re.I,
                )
            if above and not (
                closing
                and closing > float(above[1])
                and flows
                and all(d["net_flow"] > 0 for d in flows["days"])
            ):
                return wording.say("收盘价或单基金净申赎不满足计划条件")
            # An English fallback may veto a contradiction, never waive missing flows.
            if not fallback:
                fallback = re.search(
                    r"\bor (?:the )?(?:stock )?(?:closes?|closing "
                    r"price)(?: is)? (?:at or below|no higher than|≤) "
                    r"(?:\$|USD )?(\d+(?:\.\d+)?)(?![\d%]|\.\d)",
                    evidence,
                    re.I,
                )
            if (
                fallback
                and closing
                and closing > float(fallback[1])
                and flows
                and (
                    all(d["net_flow"] > 0 for d in flows["days"])
                    or (
                        re.search(r"净流出|\bnet outflows?\b", evidence, re.I)
                        and not any(d["net_flow"] < 0 for d in flows["days"])
                    )
                )
            ):
                return wording.say("收盘价和单基金净申赎与所选结果矛盾")
        if checkpoints.closing(point) and not self.readings.get("official_close"):
            return wording.say("缺少正式收盘记录")
        if kind == "holdings" and not self.readings.get("holdings_at_entry"):
            return wording.say("缺少首笔成交时的持仓名单，当前持仓仅供参考")
        if kind in ("earnings", "filing"):
            if self.readings.get("moving_average"):
                # Price is above both levels on this path. Only affirmative evidence can
                # settle a remaining operational test, not silence in the quarterly report.
                if not any(
                    not d["clipped"]
                    and d["kind"] in {"release", "call", "filing", "announcement"}
                    and re.search(
                        r"production|output|supply|profit|margin|operations?|deliveries|产量|生产|盈利|经营|交付",
                        quote,
                        re.I,
                    )
                    for d, quote in cited
                ):
                    return wording.say("股价已过两条线，尚缺公司对经营影响的明确说明。")
            required = self.readings.get("quarter_checks") or {}
            if required.get("metric") == "operating_margin" and required.get("met") is None:
                positive = answer == point["outcomes"][0]["key"]
                reason = (
                    r"customer (?:loss|attrition|churn)|los(?:s|ing).{0,20}(?:customers|market share)"
                    r"|competitiv(?:eness|e position)|客户流失|竞争力下降"
                    if positive
                    else r"temporary|transitory|one.time|product mix|产品组合|暂时性"
                )
                if not any(
                    doc["kind"] == "call"
                    and not doc["clipped"]
                    and management(doc, quote)
                    and re.search(reason, quote, re.I)
                    for doc, quote in cited
                ):
                    return wording.say("利润率不能证明成因，尚缺管理层对主要原因的明确说明。")
            if kind == "filing" and (point.get("source") or {}).get("form"):
                if not any(
                    d["source"] == "SEC EDGAR" and checkpoints.qualifying_filing(point, d) for d, _ in cited
                ):
                    return wording.say("尚未在计划指定的申报表中定位到相符引文。")
            if not any(
                d["kind"]
                in {
                    "release",
                    "filing",
                    "announcement",
                    "agreement",
                    "attachment",
                    "call",
                    "remarks",
                    "presentation",
                    "partial_call",
                }
                for d, _ in cited
            ):
                return wording.say("缺少可在公司原文中定位的依据")
            outcome = next((o for o in point["outcomes"] if o["key"] == answer), {})
            need = outcome.get("evidence") or ""
            # A result explicitly tied to the main Q&A cannot be read off prepared remarks,
            # an analyst's question, a translated excerpt or a release. "Either" remains either.
            if kind == "earnings":
                for prior in point["outcomes"]:
                    if prior["key"] == answer:
                        break
                    clause = prior.get("evidence") or ""
                    if (
                        re.search(r"问答|Q\s*&\s*A|question.and.answer", clause, re.I)
                        and not re.search(r"或|\bor\b", clause, re.I)
                        and not self.complete("call")
                    ):
                        return wording.say("还需在完整的主场电话会问答中核实管理层原话。")
                claim = (point.get("question") or "") + " " + need
                if re.search(r"问答|Q\s*&\s*A|question.and.answer", claim, re.I) and not re.search(
                    r"(?:业绩稿|新闻稿|财报稿|release).{0,8}(?:或|\bor\b).{0,18}(?:电话会|问答|call|Q&A)"
                    r"|(?:电话会|问答|call|Q&A).{0,8}(?:或|\bor\b).{0,20}(?:业绩稿|新闻稿|release)",
                    claim,
                    re.I,
                ):
                    # Checking the *absence* of counterevidence needs the complete document.
                    # It cannot require a verbatim quotation of something nobody said.
                    negative_test = re.search(r"完整问答(?:中)?(?:排除|未见|未提及)", need)
                    if not self.complete("call") or (
                        not negative_test and not any(management(d, q, in_qa=True) for d, q in cited)
                    ):
                        return wording.say("还需在完整的主场电话会问答中核实管理层原话。")
                if re.search(
                    r"完整.{0,6}(?:业绩稿|新闻稿|财报稿)|\b(?:full|"
                    r"complete) (?:(?:earnings|press|results) )?release\b",
                    need,
                    re.I,
                ) and not self.complete("release"):
                    return wording.say("未取得完整的当季业绩稿")
            if _REMARKS.search(need) and self._missing_remarks(need):
                return wording.say("尚未取得当季电话会预备讲稿")
            if re.search(
                r"完整.{0,15}(?:业绩|财报|电话会)|排除.{0,10}(?:合约|转弱)"
                r"|\b(?:full|complete) (?:main |earnings |conference |results ){0,2}call\b"
                r"|\brule out (?:weaker |weakening )?contract prices?\b",
                need,
                re.I,
            ) and _CALL.search(text):
                if not (self.complete("release") and self.complete("call")):
                    return wording.say("必须先核对完整业绩稿和主场电话会问答")
                if "预备讲稿" in need and not self.complete("remarks"):
                    return wording.say("尚未取得当季电话会预备讲稿")
            limited = _CALL.search(text) and _RELEASE.search(text)
            statements = [
                (d, q)
                for d, q in cited
                if (not limited or d["kind"] in {"release", "call"}) and management(d, q)
            ]
            sentences = issuer_sentences(self.documents, bool(limited))
            if ("GAAP" in text and "毛利率" in text and "合约" in text) or (
                re.search(r"\bGAAP\b", text, re.I)
                and re.search(r"\bgross margins?\b", text, re.I)
                and re.search(CONTRACT, text, re.I)
            ):
                if limited and not any(d["kind"] in ("call", "release") for d, _ in cited):
                    return wording.say("需引用当季业绩稿或主场电话会原文")
                return price_guard(
                    point,
                    answer,
                    self.readings,
                    [q for _, q in statements],
                    self.complete("release") and self.complete("call"),
                    sentences,
                )
            if _nand_shipments(text):
                return nand_guard(
                    point,
                    answer,
                    statements,
                    self.period,
                    sentences,
                    self.readings.get("product_guidance", []),
                )
        return ""
