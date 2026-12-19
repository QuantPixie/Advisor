"""Two independent opinions on frozen evidence, always subordinate to human labels.

Automatic review needs both answers and counts only two explicit approvals as permission
to take a shortcut. Mixed review requires a human audit, expanded to all remaining cases
after a failed spot check. All modes use the same replay grading rules.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from . import calibration_policy as policy
from . import wording

# Separate from the replay operating point. A change here invalidates the AI reference,
# not a human's answer on unchanged evidence or the existing standard triage reference.
PROTOCOL = 1
MODES = ("mixed", "auto", "manual")
FINISHED = {"passed", "rejected", "insufficient", "review", "diagnostic"}
AUDIT_MIN = 10


@dataclass
class Assessment:
    pending: list[dict]
    mistakes: list[dict]
    early: bool


def answered(case: dict) -> bool:
    # An explicit "uncertain" is an answer. A missing vote or a failed request is not.
    return case["error_a"] == case["error_b"] == ""


def agreement(case: dict) -> bool:
    return answered(case) and case["a"] is not None and case["a"] == case["b"]


def assess(row: dict, plan: dict, cases: list[dict]) -> Assessment:
    """Populate the report from stored human labels and the current review protocol."""
    screen = row["use"] == "screen"
    mode = "standard" if screen else plan["mode"]
    human = sum(c["expected"] is not None for c in cases)
    if mode == "auto" and human == len(cases):
        # No unlabelled material: all references came from people.
        mode = "manual"
    finished = (
        plan["state"] == "done"
        and plan["protocol"] == PROTOCOL
        and len(plan["models"]) == len(set(plan["models"])) == 2
    )
    automatic = finished and mode == "auto"
    assisted = finished and mode == "mixed"
    agreed = [c for c in cases if agreement(c)]
    disputed = sum(answered(c) for c in cases) - len(agreed)
    # The batch ID is random and frozen before anyone sees the verdicts. Do not
    # re-draw when the user reloads, switches modes or submits an answer.
    order = sorted(
        [c for c in agreed if not (c["actual"] and not c["a"])],
        key=lambda c: hashlib.sha256((row["id"] + c["key"]).encode()).digest(),
    )
    audit = {c["key"] for c in order[: max(AUDIT_MIN, (len(order) + 9) // 10)]}
    expanded = any(c["expected"] is not None and c["expected"] != c["a"] for c in agreed)
    pending, mistakes = [], []
    accepted = 0
    for c in cases:
        label = c["expected"]
        if label is None:
            if automatic and answered(c):
                label = int(c["a"] == c["b"] == 1)
            elif (
                assisted
                and agreement(c)
                and not expanded
                and c["key"] not in audit
                and not (c["actual"] and not c["a"])
            ):
                label = c["a"]
            else:
                pending.append(c)
                continue
            accepted += 1
        if c["actual"] and not label:
            mistakes.append(c)
    authoritative_wrong = row["wrong"]
    if not screen:
        row.update(pending_count=len(pending), wrong=len(mistakes), labeled=human + accepted)
    # A decisive human error (or a miss against standard triage) cannot be undone
    # by accumulating more yes votes. For expedite the denominator is fixed at run end.
    early = bool(
        authoritative_wrong
        and (row["use"] != "expedite" or authoritative_wrong * 100 > policy.MAX_EXTRA * row["actions"])
    )
    # A batch can finish with individual call failures. Let the reader preview
    # just the missing votes again without sending completed ones a second time.
    interrupted = plan["state"] == "done" and (not finished or (automatic and bool(pending)))
    row.update(
        mode=mode,
        human=human,
        human_pending=len(pending) if mode == "manual" or assisted else 0,
        target=policy.MIN_ACTIONS[row["use"]],
        shortfall=max(0, policy.MIN_ACTIONS[row["use"]] - row["actions"]),
        inherited=row.pop("carried", 0),
        inherited_labels=plan["inherited_labels"],
        diagnose=bool(plan["diagnose"]),
        early_stop=early,
        ai=dict(
            state="interrupted" if interrupted else plan["state"],
            models=plan["models"],
            calls=plan["attempts"],
            total=plan["ceiling"],
            tokens=plan["tokens"],
            agreed=len(agreed),
            disputed=disputed,
            audit=len(audit) if assisted else 0,
            expanded=expanded and assisted,
            reviewed=accepted,
            errors=sum(bool(c[k]) for c in cases for k in ("error_a", "error_b")),
        ),
    )
    return Assessment(pending, mistakes, early)


def outcome(row: dict, assessment: Assessment) -> tuple[str, str]:
    if assessment.early and not row["diagnose"]:
        if row["use"] == "screen":
            return "rejected", wording.say("已误筛重要新闻，本次验收提前结束，未继续调用。")
        return "rejected", wording.say(
            "已确认的错误提速超过允许范围，验收提前结束。已有判断全部保留，无须再评剩余材料。"
        )
    if row["early_stop"]:
        return "rejected", wording.say("本批已超过允许的错误数。继续复核仅用于诊断，不能据此启用。")
    state, message = policy.grade(row)
    if state == "review" and row["ai"]["expanded"]:
        message = wording.say("人工复核与两位评审的一致结论冲突，其余样本改由人工逐条核对。")
    elif state == "review" and row["mode"] == "auto" and row["ai"]["state"] in ("interrupted", "failed"):
        message = wording.say("部分样本未收到两份有效答复。请重新预览并确认补审，无需人工抽查。")
    elif state == "review" and row["mode"] != "manual" and row["ai"]["state"] != "done":
        message = wording.say("材料已备好。先预览独立评审的费用，或切换为完全人工评审。")
    return state, message
