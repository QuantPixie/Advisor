"""Which role of the team owns which standard-model task and decision-model use, and what a role may do.

Kept free of the service's other modules so that ``llm.py`` and ``jev.py`` can ask it. A role's
permissions only ever narrow what a task may do (invariant 1 is the desk's, never a role's): a role
switched off from the web searches no more, from the advisors consults no more, and from decision
models has every decision-model use of its own switched off, whatever the task or the use would
otherwise allow. The switch keeps its stored key, ``jev``, from when Jev was the only decision model. What a
role is told before each of its tasks is a prompt of its own (``ROLE_PROMPT``), read and reworded on
the Models page like any other (invariant 15).
"""

from __future__ import annotations

from typing import Any

ROLE_TASKS: dict[str, tuple[str, ...]] = {
    "lead": ("assistant",),
    "researcher": (
        "triage",
        "comparison",
        "research",
        "reading",
        "brief",
        "calibration_judge",
        "checkpoint_source",
        "event_search",
    ),
    "planner": (
        "allocation",
        "gate",
        "analysis",
        "review",
        "checkpoint",
        "checkpoint_fast",
        "discussion",
        "draft_check",
        "compaction",
        "event_criteria",
    ),
    "trader": ("event_judge", "event_review", "event_corroboration", "intraday"),
    "reader": (),
}
ROLE_JEV: dict[str, tuple[str, ...]] = {
    "lead": (),
    "researcher": ("screen", "same_story", "research", "sentinel", "event_match"),
    "planner": ("expedite", "consistency", "plan_basis"),
    "trader": ("event_source", "intraday"),
    "reader": (),
}
# What a role may be switched off from, in the order the page shows them.
PERMISSIONS: dict[str, tuple[str, str]] = {
    "web": (
        "上网查证",
        "关掉后，这个角色的任务不再上网搜索和读网页。研判之前的查证由信息收集专家来做：关掉它的上网，研判也不再查证",
    ),
    "advisors": ("请教顾问", "关掉后，这个角色的任务遇到难题也不再请教更强的顾问模型"),
    "jev": ("使用决策模型", "关掉后，这个角色名下的决策模型用途全部停用，这些步骤只用标准模型来做"),
}
ROLE_PERMISSIONS: dict[str, tuple[str, ...]] = {
    "lead": ("web", "advisors"),
    "researcher": ("web", "jev"),
    "planner": ("web", "advisors", "jev"),
    "trader": ("jev",),
    "reader": (),
}
ROLE_PROMPT = {role: f"role_{role}" for role in ("lead", "researcher", "planner", "trader")}
OWNER = {task: role for role, tasks in ROLE_TASKS.items() for task in tasks}
USE_OWNER = {use: role for role, uses in ROLE_JEV.items() for use in uses}


def defaults() -> dict[str, Any]:
    """Every permission granted: the service as it was before roles had any."""
    return {
        "permissions": {role: dict.fromkeys(keys, True) for role, keys in ROLE_PERMISSIONS.items() if keys}
    }


def allowed(team: dict[str, Any] | None, role: str | None, permission: str) -> bool:
    """Whether ``role`` may do ``permission``; a role that has no such switch is not narrowed by it."""
    if role is None or permission not in ROLE_PERMISSIONS.get(role, ()):
        return True
    return ((team or {}).get("permissions") or {}).get(role, {}).get(permission, True) is not False


def may_search(team: dict[str, Any] | None, task: str) -> bool:
    """A task searches only while its role may; a judgment's research step is the researcher's work."""
    role = OWNER.get(task)
    return allowed(team, role, "web") and (role != "planner" or allowed(team, "researcher", "web"))


def may_consult(team: dict[str, Any] | None, task: str) -> bool:
    return allowed(team, OWNER.get(task), "advisors")


def may_use_jev(team: dict[str, Any] | None, use: str) -> bool:
    return allowed(team, USE_OWNER.get(use), "jev")


def problem(value: Any) -> str | None:
    """Why a ``team`` settings patch cannot be kept, in English for the log; None when it can."""
    if not isinstance(value, dict) or set(value) - {"permissions"}:
        return "team takes only permissions"
    permissions = value.get("permissions", {})
    if not isinstance(permissions, dict):
        return "permissions must be an object"
    for role, switches in permissions.items():
        if role not in ROLE_PERMISSIONS or not isinstance(switches, dict):
            return f"unknown role {role!r}"
        for key, on in switches.items():
            if key not in ROLE_PERMISSIONS[role] or type(on) is not bool:
                return f"{role}.{key} is not a switch of that role"
    return None
