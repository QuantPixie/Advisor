"""Check event actions and one-week price ranges before the independent language review."""

from __future__ import annotations

import re

from . import wording

# A general adverse outcome can accidentally swallow a *named* exit trigger. Act on a literal
# overlap with the analyst's own question AND exit condition, never on a news headline or ticker.
_ADVERSE = re.compile(
    r"有问题|不利|有瑕疵|有异常|有负面|伴随问题|"
    r"(?<!no )(?<!without )\b(?:with (?:issues?|problems?|concerns?)|"
    r"adverse (?:outcome|developments?|findings?)|(?:some|minor|other|new) (?:issues?|problems?|concerns?)|"
    r"red flags?|negative developments?)\b",
    re.I,
)
_EXIT_TERMS = (
    ("重述", "restatement"),
    ("违规", "violation"),
    ("违约", "default"),
    ("停牌", "trading halt"),
    ("退市", "delisting"),
    ("撤销许可", "license revocation", "licence revocation"),
    ("破产", "bankruptcy"),
)
_NEGATION = (
    r"(?:未|无|不涉及|不含|不包括|排除|没有|without |no |not involving |excluding |rules? out )"
    r"(?:确认|发生|发现|财务|收入|业绩|会计|债务|债券|出口|重大|实质|新的|a |financial |any |new |"
    r"confirmed |accounting |debt |material |export |regulatory )*"
)


def event_problems(judgment: dict, plan: dict) -> list[str]:
    entries = plan.get("entries") or []

    def active_buys(ref):
        return [
            entry for entry in entries if ref in entry.get("after", []) and ref not in entry.get("until", [])
        ]

    issues = []
    for sale in plan.get("exits") or []:
        if sale.get("kind") != "sell":
            continue
        for ref in sale.get("after") or []:
            if ref not in (sale.get("until") or []) and any(
                sale.get("sell_pct") == 100 or buy.get("price") is None for buy in active_buys(ref)
            ):
                issues.append(
                    wording.say("{ref} 的结果既触发买入又要求卖出；请区分条件或撤回冲突步骤。", ref=ref)
                )

    exit_text = ((judgment.get("if_wrong") or {}).get("exit_condition") or "").lower()
    for event in plan.get("events") or []:
        question = event.get("question", "").lower()
        for outcome in event.get("outcomes") or []:
            ref = f"{event['id']}.{outcome['key']}"
            # Option comparisons use the midpoint of this *one-week* range. Ask the
            # writer to check for a misplaced decimal rather than guessing either end.
            low, high = outcome.get("price_low"), outcome.get("price_high")
            if low and high and 0 < min(low, high) * 10 <= max(low, high):
                issues.append(
                    wording.say(
                        "{ref} 的一周价格区间 {low} 至 {high} 上下沿相差至少十倍。"
                        "请核对单位与小数点，依证据重写区间，无法估计时两端都留空。",
                        ref=ref,
                        low=f"{low:g}",
                        high=f"{high:g}",
                    )
                )
            label = outcome.get("label", "").lower()
            if not _ADVERSE.search(label) or not active_buys(ref):
                continue
            # The event may have been retained verbatim across a change of language.
            for names in _EXIT_TERMS:
                term = next((word for word in names if word in question), None)
                if not term or not any(
                    word in exit_text and not re.search(_NEGATION + word, exit_text) for word in names
                ):
                    continue
                if not any(re.search(_NEGATION + word, label) for word in names):
                    issues.append(
                        wording.say(
                            "{ref}「{label}」仍允许买入，但问题中的「{term}」也是退出条件。"
                            "请将它与普通问题分开，严重结果下撤掉买入。",
                            ref=ref,
                            label=label,
                            term=term,
                        )
                    )
    return issues
