"""Keep expiry decisions without publishing a holder's exercise price.

A checkpoint can repeat the price in its machine-readable test, suggested
labels, follow-up instructions, outcome ranges and in a consultant's opinion.
Work on the already reviewed record only. Market data, option chains, SEC
filings and quotes from the news archive are never input to this rewrite.
"""

from __future__ import annotations

import json
import math
import re

from .privacy import checked

EXIT = re.compile(
    r"(?:看跌|看涨|期权|保护性期权|认沽|认购).{0,12}到期.{0,8}(?:平仓|处置|处理|退出|行权)"
    r"|(?:平仓|行权|交股).{0,8}(?:到期|截止)"
    r"|\b(?:put|call|option)s?\b.{0,52}\b(?:close|exercise|settle|exit|closeout)\b.{0,35}\bexpir",
    re.I,
)
DATE_OR_UNIT = r"(?![\d年月日时分秒天周季度%％倍股]|[.:：]\d|/[\d])"
# Keep unrelated quotes, standalone technical support and order levels.
PUBLIC_ZONE = re.compile(
    r"均线|持仓最?集中|期权密集区|支撑区|预期区间|阻力|未平仓量|年内低点|不预挂|对应约[0-9.]+[—至]|"
    r"covered call premium|open interest|support zone|resistance",
    re.I,
)
POSITION = re.compile(
    r"保护线|行权|到期前|到期时|钉住|续保|交股|换保|退出|留股|(?:按|同时|双)平|若高于|若低于|"
    r"平仓|净卖价|门槛|判定价|判断线|分流|估处理|intrinsic|expiry|strike|exercise",
    re.I,
)
PRICE = r"[0-9]+(?:\.[0-9]+)?"
GAP = (
    r"(?:约|大约|近|至少|超过|为|需|要|得|还|差|低|高|仍|再|有|涨|反弹|升|回升|上){0,7}"
    + PRICE
    + r"(?:%|％|美元)"
)


def _price_token(value: int | float) -> str:
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0 or value > 1_000_000:
        raise ValueError("invalid expiry threshold")
    price = f"{value:.8f}".rstrip("0").rstrip(".")
    if float(price) != value:
        raise ValueError("unsupported expiry precision")
    amount = re.escape(price) + (r"0*" if "." in price else r"(?:\.0+)?")
    return r"(?<![\d.A-Za-z])(?<!\d[:：])(?:[$＄]\s*)?" + amount + DATE_OR_UNIT + r"(?:美元|美金)?"


def _words(text: str, price: re.Pattern, boundary: str) -> str:
    if not price.search(text):
        return text

    # Keep the direction without a difference or percentage which could be
    # combined with the quoted spot price to recover the original threshold.
    def phrase(match):
        part = match[0]
        if not price.search(part) or (PUBLIC_ZONE.search(part) and not POSITION.search(part)):
            return part
        part = price.sub("行权价", part)
        part = re.sub(r"行权价(?:的)?行权价(?:格)?|行权价(?:为|是)?行权价", "行权价", part)
        part = re.sub(r"行权价(?:以上|以下)的行权价", "行权价", part)
        part = re.sub(r"行权价减现价是" + PRICE + r"美元", "按行权价与现价之差估算", part)
        part = re.sub(
            r"行权价(?:看跌|看涨)内在价值"
            + PRICE
            + r"(?:美元)?(?:，标记"
            + PRICE
            + r"(?:低了"
            + PRICE
            + r")?)?",
            "按内在价值核对期权标价",
            part,
        )
        part = re.sub(r"离行权价[还只]?差" + GAP, "尚未达到行权价", part)
        part = re.sub(r"比行权价低" + GAP, "低于行权价", part)
        part = re.sub(
            r"(?:从|由)" + PRICE + r"(?:美元)?(?:回到|涨回|反弹至)行权价(?:需|要)" + GAP,
            "股价需反弹才能回到行权价",
            part,
        )
        part = re.sub(r"现价回到行权价(?:需|要)" + GAP, "股价需反弹才能回到行权价", part)
        part = re.sub(r"回到行权价(?:需|要)" + GAP, "股价仍需反弹才能回到行权价", part)
        part = re.sub(r"略(低|高)于行权价（如\s*[\x60‘’“”'\"$#0-9. ]+）", r"略\1于行权价", part)
        part = re.sub(r"上限应低于行权价，如" + PRICE, "上限应低于行权价", part)
        part = re.sub(r"判定价从" + PRICE + r"(?:美元)?改为行权价", "判定价调整为行权价", part)
        part = part.replace("收盘仍在行权价之上", "收盘价高于行权价")
        part = part.replace("股价已在行权价以下", "股价低于行权价")
        part = part.replace("已经在行权价下方", "股价低于行权价")
        part = part.replace("股价需反弹才能回到行权价，超过", "回到行权价所需的涨幅超过")
        part = part.replace("股价仍需反弹才能回到行权价，高于", "回到行权价所需的涨幅高于")
        part = part.replace("行权价看跌期权的保护线", "看跌期权的保护线")
        part = part.replace("处理行权价看跌期权", "如有相应看跌期权，复核处理方式")
        part = part.replace("用行权价作为判断线", "以行权价为判断线")
        part = part.replace("行权价这1档", "行权价对应的合约").replace("行权价这一档", "行权价对应的合约")
        part = re.sub(
            r"(?<!若)(周[一二三四五])?股价(在|回到)行权价以上，看跌期权就作废了",
            r"若\1股价\2行权价以上，看跌期权将失效",
            part,
        )
        part = part.replace(
            "仅适用于行权价上方减半并换保后的余股", "若股价高于行权价且选择减半并续保，仅对余股执行"
        )
        return part.replace("行权价", boundary)

    result = re.sub(r"[^。；！？\n]+", phrase, text)
    return checked(result) if result != text else text


def _apply(value, price, boundary, field=""):
    if isinstance(value, dict):
        return {k: _apply(v, price, boundary, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_apply(v, price, boundary, field) for v in value]
    if isinstance(value, str) and field not in (
        "id",
        "url",
        "prior_url",
        "at",
        "key",
        "strategy_id",
        "quote",
        "date",
    ):
        return _words(value, price, boundary)
    return value


def _range(outcome, value, boundary):
    lo, hi = outcome.get("price_low"), outcome.get("price_high")
    if value not in (lo, hi):
        return

    def name(amount):
        if amount == value:
            return boundary
        _price_token(amount)
        return f"{amount:g}美元"

    if lo and hi:
        interval = name(lo) if lo == hi else name(lo) + "至" + name(hi)
        lead = outcome.get("then") or ""
        suffix = "之后一周预计股价为" + interval + "。"
        outcome["then"] = checked(lead.rstrip("。") + "。" + suffix if lead else suffix)
    outcome["price_low"] = outcome["price_high"] = None


def relative_exits(record: dict, original: dict) -> None:
    """Unlink a derivative exit test before the public reader builds charts."""
    analysis = record.get("analysis") or {}
    plan = analysis.get("plan") or {}
    # A news trigger is a condition in the plan. State that condition
    # without suggesting an investor has executed or authorised the step.
    for event in plan.get("checkpoints") or []:
        if event.get("what") == "开盘执行已触发的减半":
            event["what"] = "若符合减半条件且有持股，在开盘时处理"
        for outcome in event.get("outcomes") or []:
            if outcome.get("then") == "已经触发的就全部离场。":
                outcome["then"] = "若已符合退出条件且有持股，全部退出。"
    for item in (plan.get("later") or {}).get("sells") or []:
        if item.get("why") == "迟交已经触发减半；开盘只选择退出方式，不再判断要不要减。":
            item["why"] = "迟交符合计划的减半条件。如有持股，开盘时只需选择退出方式。"
    if (plan.get("change") or "").startswith("上一版的「迟交减半」已触发"):
        plan["change"] = checked(
            plan["change"].replace("上一版的「迟交减半」已触发", "迟交符合上版计划的减半条件", 1)
        )
    edits = {}
    for event in plan.get("checkpoints") or []:
        check = event.get("check") or {}
        if check.get("metric") != "price" or not EXIT.search(str(event.get("what") or "")):
            continue
        level = check.get("value")
        token = re.compile(_price_token(level))
        if "到期前平仓" in event.get("what", "") and "期权" in event["what"]:
            event["what"] = "若持有相应期权，到期前如何处理"
        event.pop("check")
        # A price trigger can be independent of the option's strike. Call it
        # the comparison level unless the matching strike is explicit.
        claim = json.dumps(original.get("analysis") or {}, ensure_ascii=False)
        same_strike = any(
            re.search(r"行权价(?:为|是)?\s*$", claim[max(0, m.start() - 8) : m.start()])
            or re.match(r"(?:的)?(?:看跌|看涨)(?:期权)?", claim[m.end() :])
            for m in token.finditer(claim)
        )
        boundary = "行权价" if same_strike else "相应触发价"
        for outcome in event.get("outcomes") or []:
            _range(outcome, level, boundary)
        edits[level] = token, boundary
    # An exercise instruction can belong to a sibling event (e.g. a
    # trading halt) rather than the event carrying the expiry price test.
    # Only restore a fixed action when both comparisons in the source point
    # to this exact level and duplicate selling was explicitly ruled out.
    raw_events = (original.get("analysis", {}).get("plan") or {}).get("checkpoints") or []
    for price, boundary in edits.values():
        record["analysis"] = _apply(record["analysis"], price, boundary)
        for event in record["analysis"]["plan"].get("checkpoints") or []:
            match = next((c for c in raw_events if c.get("id") and c["id"] == event.get("id")), {})
            for outcome in event.get("outcomes") or []:
                then = outcome.get("then") or ""
                missing = f"股价低于{boundary}时，若股价不低于{boundary}"
                if missing not in then:
                    continue
                raw = next(
                    (
                        r
                        for r in match.get("outcomes") or []
                        if r.get("key") and r["key"] == outcome.get("key")
                    ),
                    {},
                )
                source = raw.get("then") or ""
                if not re.search(
                    "股价低于"
                    + price.pattern
                    + r"时，通过券商行权[^。；]{0,80}不另卖[^。]{0,36}若股价不低于"
                    + price.pattern,
                    source,
                ):
                    raise ValueError("incomplete expiry condition")
                action = (
                    f"若股价低于{boundary}且持有相应期权，可通过券商行权交股，"
                    f"不要重复卖出同一批股票。若股价不低于{boundary}"
                )
                outcome["then"] = checked(then.replace(missing, action))
        ctx = record.get("context") or {}
        if "advice" in ctx:
            ctx["advice"] = _apply(ctx["advice"], price, boundary)
        for row in (ctx.get("sources") or {}).values():
            if row.get("claim") and row.get("kind") != "news":
                row["claim"] = _words(row["claim"], price, boundary)
