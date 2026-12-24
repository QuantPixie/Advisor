"""Editable terms for one plan event. A draft can never arm an order."""

import calendar
import re
from datetime import timedelta

from . import wording
from .event_watch import EVENT_FORMS, FORMS, FilingHTML, day, doc_day
from .sources.rtpr import HEADLINE_FORM, HEADLINE_SOURCE, WIRE_FORM
from .util import finite, market_day


def filing_form(event):
    spec = event.get("source") or {}
    if spec.get("kind") == "sec_filing" and spec.get("form") in FORMS:
        return spec["form"]
    if spec.get("kind") == "sec_event" and spec.get("form") in EVENT_FORMS:
        return spec["form"]
    # Read the evidence defining each outcome too. Trading instructions are not a source.
    text = " ".join(
        [
            *(event.get(k) or "" for k in ("what", "question", "when")),
            *(o.get("evidence") or "" for o in event.get("outcomes", ())),
        ]
    )
    forms = set(re.findall(r"(?<![A-Z0-9])(10-[QK]|8-K)(?![A-Z0-9]|/A\b)", text.upper().replace("‑", "-")))
    litigation = re.search(
        r"(?:SEC|美国证监会)\s*(?:正式|民事|提起|的|向法院)*\s*"
        r"(?:起诉|诉讼|提告|charges?\b|sues?\b|litigation releases?\b)"
        r"|(?:起诉|被告|诉讼).{0,8}(?:SEC|美国证监会)\b|litigation release\b",
        text,
        re.I,
    )
    if litigation:
        forms.add("SEC-LR")
    if not forms:
        if re.search(r"季报|季度报告|quarterly report", text, re.I):
            forms.add("10-Q")
        if re.search(r"年报|年度报告|annual report", text, re.I):
            forms.add("10-K")
    if forms == {"8-K", "SEC-LR"}:
        return "8-K+SEC-LR"
    return forms.pop() if len(forms) == 1 else None


def notice_period(body):
    # NT submission metadata can identify the notice day, not the period of the delayed report.
    parser = FilingHTML()
    parser.feed(body.decode("utf-8", errors="replace"))
    parser.close()
    text = " ".join(" ".join(parser.fragments).split())
    dates = {
        doc_day(value)
        for value in re.findall(
            r"\bFor Period Ended\s*:\s*([A-Za-z]+ \d{1,2}, \d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4})",
            text,
            re.I,
        )
    }
    return dates.pop() if len(dates) == 1 and parser.closed else None


async def filing_rows(sec, cik, event):
    rows = await sec.event_rows(cik)
    form = filing_form(event)
    due = day((event.get("source") or {}).get("due")) or day((event.get("at") or "")[:10])
    candidates = [
        r
        for r in rows
        if form
        and due
        and r.get("form") == "NT " + form
        and day(r.get("filingDate"))
        and 0 <= (due - day(r["filingDate"])).days <= 20
    ]
    if len(candidates) == 1:
        row = candidates[0]
        period = notice_period(await sec.primary_document(cik, row))
        if period:
            rows = [r | {"notice_period": period.isoformat()} if r is row else r for r in rows]
    return rows


def filing_period(rows, form, due):
    if not form or not due:
        return None, ""
    notices = {
        day(r.get("notice_period"))
        for r in rows
        if r.get("form") == "NT " + form
        and day(r.get("filingDate"))
        and 0 <= (due - day(r["filingDate"])).days <= 20
        and day(r.get("notice_period"))
        and 0 <= (due - day(r["notice_period"])).days <= 120
    }
    if len(notices) == 1:
        return notices.pop(), wording.say("报告期来自 SEC 延迟申报通知。")
    periods = sorted(
        {
            day(r.get("reportDate"))
            for r in rows
            if r.get("form") in ("10-Q", "10-K") and day(r.get("reportDate")) and day(r["reportDate"]) < due
        },
        reverse=True,
    )
    if len(periods) < 2:
        return None, ""
    last, prior = periods[:2]
    if not 79 <= (last - prior).days <= 102:
        return None, ""
    # Fiscal months or 13-week calendars, only for the immediately following quarter.
    if all(p.day == calendar.monthrange(p.year, p.month)[1] for p in (last, prior)):
        month = (last.month + 2) % 12 + 1
        year = last.year + (last.month >= 10)
        next_end = last.replace(year=year, month=month, day=calendar.monthrange(year, month)[1])
    elif last.weekday() == prior.weekday() and (last - prior).days in (91, 98):
        next_end = last + timedelta(weeks=13)
    else:
        return None, ""
    if not 0 <= (due - next_end).days <= 100:
        return None, ""
    return next_end, wording.say("报告期按该公司最近两季的财务日历推算，请在确认预授权前核对。")


def draft(event, rows, price, quote=None, *, wire=False, headline=False, names=()):
    """``wire``: the RTPR push is live and filed. ``headline``: the reader lets a headline alone
    trigger. ``names``: what the stock's own releases most likely call the company, to edit."""
    source = event.get("source") or {}
    form = filing_form(event)
    if (
        not form
        and wire
        and re.search(
            r"新闻稿|业绩稿|RTPR|press release",
            " ".join(event.get(k) or "" for k in ("what", "question", "when")),
            re.I,
        )
    ):
        # A plan that waits for a press release: the headline alone where the reader allows
        # that, else the headline as a second condition beside the company's own 8-K.
        form = HEADLINE_FORM if headline else WIRE_FORM
    due = day(source.get("due")) or day((event.get("at") or "")[:10])
    current = form in EVENT_FORMS or form == HEADLINE_FORM
    period = None if current else day(source.get("period"))
    notes = []
    if form and not due:
        due = market_day() + timedelta(days=13)
        notes.append(wording.say("计划未指定日期，草稿按含今天在内的 14 个美东自然日监测。"))
    if form in FORMS and not period:
        period, note = filing_period(rows, form, due)
        if note:
            notes.append(note)
    if not form:
        notes.append(wording.say("计划没有明确适用的公告类型。已列出各走向的订单草稿，暂不生成预授权。"))
    elif not due or (not current and not period):
        notes.append(wording.say("缺少可核实的财报日期。已保留订单草稿，暂不生成预授权。"))
    elif due < market_day():
        notes.append(wording.say("监测截止日已过，请核对当前计划。"))
    elif (due - market_day()).days >= 14:
        notes.append(wording.say("预授权最长有效 14 天，可能在计划的监测截止日前到期。"))
    orders = {}
    extended = False
    for o in event["outcomes"]:
        orders[o["key"]] = None
        acts = o.get("acts") or []
        if len(acts) != 1:
            continue
        act = acts[0]
        ticket = act.get("advance") or {}
        side = ticket.get("side")
        if (
            side not in ("buy", "sell")
            or act.get("price") is not None
            or act.get("stopped")
            or act.get("in_options")
            or act.get("way") == "options"
        ):
            continue
        key = "shares" if side == "buy" else "sell_pct"
        qty = finite(ticket.get(key))
        if not (qty and qty > 0 and qty.is_integer()):
            continue
        limit = finite(ticket.get("limit_price"))
        if limit is None or limit <= 0:
            if side == "buy":
                low, high = finite(o.get("price_low")), finite(o.get("price_high"))
                limit = high if low is not None and high is not None and 0 < low <= high else None
                note = (
                    "“{label}”的最高买价按这一走向的预估区间上沿预填。"
                    "这是实际可成交的最高价，确认预授权前可以调低或调高。"
                    if limit is not None
                    else "“{label}”缺少预计价格区间，无法确定最高买价。"
                )
            else:
                limit = finite((quote or {}).get("bid")) or finite(price)
                if limit is None or limit <= 0:
                    notes.append(
                        wording.say("“{label}”缺少可用的卖出参考价，未拟限价卖单。", label=o["label"])
                    )
                    continue
                note = "“{label}”原计划为市价卖出。草稿按参考报价设定最低卖价，低于限价不追单。"
            notes.append(wording.say(note, label=o["label"]))
        orders[o["key"]] = {
            "side": side,
            key: int(qty),
            "limit_price": round(limit, 2) if limit else None,
            "type": "limit",
        }
        then = o.get("then") or ""
        # Do not infer extended hours from a prohibition or an earnings release time.
        if re.search(r"盘前|盘后", then) or (
            re.search(r"\b(?:after[- ]hours|pre[- ]market)\b", then, re.I)
            and re.search(r"\b(?:buy|sell|place|submit|trade|execute)\b", then, re.I)
            and not re.search(
                r"\b(?:no|not|never|don['’]t|without|exclude|avoid|prohibit|regular (?:session|hours) only|"
                r"release|report|earnings|announcement)\b",
                then,
                re.I,
            )
        ):
            extended = True
    # All branches share this switch. A restriction in any one rules it out for the whole draft.
    if any(
        re.search(
            r"\b(?:regular (?:session|hours) only|(?:no|never|not|don['’]t|avoid|exclude)\b"
            r"[^.;\n]{0,48}\b(?:pre[- ]?market|after[- ]?hours|extended[- ]hours))\b",
            o.get("then") or "",
            re.I,
        )
        for o in event["outcomes"]
    ):
        extended = False
    return {
        "source": HEADLINE_SOURCE if form == HEADLINE_FORM else "sec_event" if current else "sec_filing",
        "wire_ready": wire,
        "headline_ready": bool(wire and headline),
        "names": list(names),
        "spec": {"form": form, "period": str(period) if period else "", "due": str(due) if due else ""},
        "days": max(1, min(14, (due - market_day()).days + 1)) if due else 1,
        "extended": extended,
        "fresh_seconds": 180,
        "orders": orders,
        "notes": notes,
    }
