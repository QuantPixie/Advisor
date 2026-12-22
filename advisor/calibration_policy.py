"""Predeclared acceptance tests for one fixed operating point per model and use.

The risky denominator for screening is important stories. For bypasses it is the
proposed bypasses themselves. With zero observed misses in 150 (100) independent
cases the one-sided 95% binomial upper bound would be about 2% (3%). Historical
stories can be dependent and their reference labels imperfect: these are release
criteria, not estimates of future accuracy. An extra full review costs time but
cannot suppress a finding, so it has a different loss function.
"""

from __future__ import annotations

import json
from typing import Any

from . import decision_cutoffs, wording

# Bump when the evidence contract, question wording or the grading logic changes.
REVISION = 1
MIN_VALID = {"screen": 200, "same_story": 100, "research": 100, "expedite": 50}
MIN_ACTIONS = {"screen": 20, "same_story": 100, "research": 100, "expedite": 50}
MIN_PROTECTED = 150
MIN_AVAILABILITY = 98
MAX_EXTRA = 10


def version(use: str, model: str, settings: Any) -> str:
    """A release never licenses a different candidate rule or evidence policy."""
    policy = {
        "revision": REVISION,
        "cut": decision_cutoffs.cutoffs(use, model),
        "valid": MIN_VALID[use],
        "actions": MIN_ACTIONS[use],
        "available": MIN_AVAILABILITY,
        "protected": MIN_PROTECTED,
        "extra": MAX_EXTRA,
        "important": settings["analysis"]["deep_threshold"],
    }
    if use != "screen":
        policy["fresh_hours"] = settings["analysis"]["fresh_hours"]
    if use == "research":
        policy["reuse"] = {k: v for k, v in settings["tuning"].items() if k.startswith("reuse_")}
    return json.dumps(policy, sort_keys=True, separators=(",", ":"))


def rule(use: str, saved: str = "") -> str:
    if use == "sentinel":
        return wording.say(
            "只提示，不拦截网页。任一段含有针对 AI 指令的概率达到 85% 即警示。无需新闻回放，可直接启用。"
        )
    if use == "consistency":
        return wording.say(
            "只标记，不改写研判。建议方向与结论冲突且概率达到 90% 才标记。无需新闻回放，可直接启用。"
        )
    if use == "intraday":
        return wording.say(
            "只用于已配置的日内步骤。概率至少 90%、置信度至少 80% 才采信。每笔交易仍须本人确认。"
        )
    if use == "plan_basis":
        return wording.say("仅当计划首稿只缺退出触发方式时观察补写。只记录脱敏线索，不能正式启用或代填。")
    if use == "event_match":
        return wording.say(
            "只整理事件监测的线索。概率至少 80%、置信度至少 75% 才采信，相关的唤醒查证，无关的只计数。"
            "新闻照常进入初筛，走向和订单不由它决定。"
        )
    if use == "event_source":
        return wording.say(
            "须逐份演练历史原文并确认清单。初判的概率和置信度均须达到 95%，"
            "各项须唯一匹配签署结果。标准模型独立复核，新闻回放不授予下单权限。"
        )
    policy = json.loads(saved)
    c = policy["cut"]
    if use == "screen":
        detail = wording.say(
            "重要度估计不超过 {importance}，每家公司作为报道主体或受影响的概率之和不超过 {focus}。"
            "至少 {n} 条有效，其中标准初筛达到 {threshold} 分的至少 {protected} 条，"
            "零误筛，且至少筛掉 {actions} 条。",
            importance=c["max_importance"],
            focus=c["max_focus"],
            n=policy["valid"],
            threshold=policy["important"],
            protected=policy["protected"],
            actions=policy["actions"],
        )
    elif use == "same_story":
        detail = wording.say(
            "旧报道匹配总概率至少 {match}，复述概率至少 {repeat}。"
            "至少 {n} 次拟跳过，逐条核对所选原报道，不得漏掉重要进展或认错事件。",
            match=c["match_min"],
            repeat=c["restatement_min"],
            n=policy["actions"],
        )
    elif use == "expedite":
        detail = wording.say(
            "直送概率至少 {p}，置信度至少 {k}。"
            "无待决事件时至少 {n} 次拟直送，不必要的直送不超过 {error}%。"
            "有待决事件只观察，不计入验收。",
            p=c["min_probability"],
            k=c["min_confidence"],
            n=policy["actions"],
            error=policy["extra"],
        )
    else:
        detail = wording.say(
            "在 {hours} 小时内，旧证据完整覆盖新说法的概率至少 {covered}。"
            "至少 {n} 次拟沿用，逐条核对，不得漏查新事实。",
            hours=policy["reuse"]["reuse_hours"],
            covered=c["covered_min"],
            n=policy["actions"],
        )
    return wording.say(
        "{detail} 可验收样本的回答可用率须达到 {rate}%。", detail=detail, rate=policy["available"]
    )


def grade(row: dict) -> tuple[str, str]:
    """Run completion alone never changes an operating mode."""
    use = row["use"]
    eligible = row["total"] - row["observations"]
    if row["done"] != row["total"] or not eligible:
        return "insufficient", wording.say("没有可验收的完整样本。仅观察的判断不能用于启用。")
    if row["valid"] * 100 < MIN_AVAILABILITY * eligible:
        return "rejected", wording.say(
            "有效回答 {valid}/{n}，低于 {rate}% 的可用率要求。",
            valid=row["valid"],
            n=eligible,
            rate=MIN_AVAILABILITY,
        )
    if (
        row["valid"] < MIN_VALID[use]
        or row["actions"] < MIN_ACTIONS[use]
        or (use == "screen" and row["protected"] < MIN_PROTECTED)
    ):
        if use == "screen":
            return "insufficient", wording.say(
                "有效 {valid}/{n}，重要新闻 {protected}/{minimum}，拟筛掉 {actual}/{target}。"
                "请扩大样本范围。",
                valid=row["valid"],
                n=MIN_VALID[use],
                protected=row["protected"],
                minimum=MIN_PROTECTED,
                actual=row["actions"],
                target=MIN_ACTIONS[use],
            )
        return "insufficient", wording.say(
            "拟提速 {actual}/{target}，扩大范围或积累更多独立事件后再回放。",
            actual=row["actions"],
            target=MIN_ACTIONS[use],
        )
    if row["pending_count"]:
        return "review", wording.say(
            "尚有 {count} 条待独立复核，无法判断按不允许提速处理。", count=row["pending_count"]
        )
    tolerance = MAX_EXTRA if use == "expedite" else 0
    if row["wrong"] * 100 > tolerance * row["actions"]:
        return "rejected", wording.say(
            "错误提速 {wrong}/{actions}，超过允许范围。请查看案例。",
            wrong=row["wrong"],
            actions=row["actions"],
        )
    return "passed", wording.say("已通过本次验收。只有手动启用才会改变设置。")


def state_text(state: str) -> str:
    return {
        "running": wording.say("正在独立回放，不影响实时判断统计。"),
        "cancelled": wording.say("已取消，已发出的请求仍可能收费。"),
        "failed": wording.say("回放未完成。请核对模型连接、权限及配置后重新预览。"),
        "interrupted": wording.say("服务重启或设置已变更，未自动重发。"),
    }[state]
